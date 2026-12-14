import pytest
import time
import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient

from backend.app.database import Base, get_db
from backend.app.main import app
from backend.app.config import settings
from backend.app.models.sharepoint import SharePointAllowedFolder
from backend.app.routers.sharepoint import create_admin_token, verify_admin_token
from backend.app.services.sharepoint import importer
from backend.app.services.sharepoint.graph_client import SharePointClient

BASE = "https://graph.microsoft.com/v1.0"
TOKEN_URL = "https://login.microsoftonline.com/t/oauth2/v2.0/token"

TREE = {
    "root": {"value": [
        {"id": "fold1", "name": "Quizzes", "folder": {"childCount": 2}, "parentReference": {"path": "/drives/D/root:"}},
        {"id": "fold2", "name": "Admin_Finance", "folder": {"childCount": 1}, "parentReference": {"path": "/drives/D/root:"}},
        {"id": "f_root", "name": "welcome.pptx", "file": {}, "parentReference": {"path": "/drives/D/root:"}},
    ]},
    "fold1": {"value": [
        {"id": "fold1_sub1", "name": "2024 Finals", "folder": {"childCount": 1}, "parentReference": {"path": "/drives/D/root:/Quizzes"}},
        {"id": "f_q1", "name": "Round1.pptx", "size": 100, "file": {"hashes": {"quickXorHash": "h"}}, "parentReference": {"path": "/drives/D/root:/Quizzes"}},
    ]},
    "fold2": {"value": [
        {"id": "f_fin", "name": "budget.pptx", "size": 200, "file": {"hashes": {"quickXorHash": "h"}}, "parentReference": {"path": "/drives/D/root:/Admin_Finance"}},
    ]},
}


def make_test_client(handler):
    return SharePointClient(
        tenant_id="t", client_id="c", client_secret="s",
        site_id="site1", drive_id="D",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


def mock_graph_handler(request: httpx.Request):
    url = str(request.url)
    if url == TOKEN_URL:
        return httpx.Response(200, json={"access_token": "mock_tok", "expires_in": 3600})
    if url.startswith(f"{BASE}/drives/D/root/children"):
        return httpx.Response(200, json=TREE["root"])
    if url.startswith(f"{BASE}/drives/D/items/fold1/children"):
        return httpx.Response(200, json=TREE["fold1"])
    if url.startswith(f"{BASE}/drives/D/items/fold2/children"):
        return httpx.Response(200, json=TREE["fold2"])
    if url.startswith(f"{BASE}/drives/D/items/fold1"):
        return httpx.Response(200, json={"id": "fold1", "name": "Quizzes", "folder": {}, "parentReference": {"path": "/drives/D/root:"}})
    if url.startswith(f"{BASE}/drives/D/items/fold2"):
        return httpx.Response(200, json={"id": "fold2", "name": "Admin_Finance", "folder": {}, "parentReference": {"path": "/drives/D/root:"}})
    if url.startswith(f"{BASE}/drives/D/items/fold1_sub1"):
        return httpx.Response(200, json={"id": "fold1_sub1", "name": "2024 Finals", "folder": {}, "parentReference": {"id": "fold1", "name": "Quizzes", "path": "/drives/D/root:/Quizzes"}})
    if url.startswith(f"{BASE}/drives/D/items/f_q1"):
        return httpx.Response(200, json=TREE["fold1"]["value"][1])
    if url.startswith(f"{BASE}/drives/D/items/f_fin"):
        return httpx.Response(200, json=TREE["fold2"]["value"][0])
    if "search(q=" in url:
        # Mock search response
        if "Round1" in url or "pptx" in url:
            return httpx.Response(200, json={"value": [
                {
                    "id": "f_q1",
                    "name": "Round1.pptx",
                    "size": 1024,
                    "lastModifiedDateTime": "2024-01-01T00:00:00Z",
                    "file": {"hashes": {"quickXorHash": "h"}},
                    "parentReference": {"id": "fold1", "name": "Quizzes", "path": "/drives/D/root:/Quizzes"},
                },
                {
                    "id": "fold1",
                    "name": "Quizzes",
                    "folder": {"childCount": 2},
                    "parentReference": {"path": "/drives/D/root:"},
                }
            ]})
        return httpx.Response(200, json={"value": []})
    return httpx.Response(404, json={"error": {"message": "Not found"}})


@pytest.fixture
def db_session():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def api_client(db_session, monkeypatch):
    def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db

    sp_client = make_test_client(mock_graph_handler)
    monkeypatch.setattr("backend.app.routers.sharepoint.get_sharepoint_client", lambda: sp_client)

    client = TestClient(app)
    try:
        yield client
    finally:
        app.dependency_overrides.clear()


def test_admin_password_verification(api_client, monkeypatch):
    from backend.app.models.auth import AuthUser
    from backend.app.services.auth.dependencies import require_admin
    app.dependency_overrides[require_admin] = lambda: AuthUser(id="adm1", display_name="Admin", role="admin", status="active", provider="microsoft")
    from backend.app.models.auth import AuthUser
    from backend.app.services.auth.dependencies import require_admin
    app.dependency_overrides[require_admin] = lambda: AuthUser(id="adm1", display_name="Admin", role="admin", status="active", provider="microsoft")
    monkeypatch.setattr(settings, "SHAREPOINT_ADMIN_PASSWORD", "secret123")

    # Wrong password
    res = api_client.post("/api/v1/sharepoint/admin/verify", json={"password": "wrong"})
    assert res.status_code == 401
    assert "Incorrect admin password" in res.json()["detail"]

    # Correct password
    res = api_client.post("/api/v1/sharepoint/admin/verify", json={"password": "secret123"})
    assert res.status_code == 200
    data = res.json()
    assert data["success"] is True
    assert "token" in data
    assert verify_admin_token(data["token"]) is True


def test_admin_token_expiration_and_tampering(monkeypatch):
    monkeypatch.setattr(settings, "SHAREPOINT_ADMIN_PASSWORD", "testpass")
    token = create_admin_token()
    assert verify_admin_token(token) is True

    # Tampered signature
    parts = token.split(":")
    tampered = f"{parts[0]}:deadbeef"
    assert verify_admin_token(tampered) is False

    # Expired token
    expired = f"{int(time.time()) - 100}:{parts[1]}"
    assert verify_admin_token(expired) is False


def test_admin_endpoints_require_token(api_client):
    res = api_client.get("/api/v1/sharepoint/admin/browse?drive_id=D")
    assert res.status_code == 401

    res = api_client.get("/api/v1/sharepoint/admin/allowed-folders?drive_id=D")
    assert res.status_code == 401

    res = api_client.post("/api/v1/sharepoint/admin/allowed-folders", json={"drive_id": "D", "folder_id": "fold1"})
    assert res.status_code == 401


def test_admin_browse_and_manage_folders(api_client, db_session, monkeypatch):
    from backend.app.models.auth import AuthUser
    from backend.app.services.auth.dependencies import require_admin
    app.dependency_overrides[require_admin] = lambda: AuthUser(id="adm1", display_name="Admin", role="admin", status="active", provider="microsoft")
    monkeypatch.setattr(settings, "SHAREPOINT_ADMIN_PASSWORD", "pass123")
    auth_res = api_client.post("/api/v1/sharepoint/admin/verify", json={"password": "pass123"}).json()
    token = auth_res["token"]
    headers = {"x-admin-token": token}

    # 1. Admin browse at root: sees all folders (Quizzes, Admin_Finance)
    res = api_client.get("/api/v1/sharepoint/admin/browse?drive_id=D", headers=headers)
    assert res.status_code == 200
    data = res.json()
    folder_names = [f["name"] for f in data["folders"]]
    assert "Quizzes" in folder_names
    assert "Admin_Finance" in folder_names
    # Initially neither is allowed
    for f in data["folders"]:
        assert f["is_allowed"] is False

    # 2. Add Quizzes to allowed folders
    add_res = api_client.post(
        "/api/v1/sharepoint/admin/allowed-folders",
        headers=headers,
        json={
            "drive_id": "D",
            "folder_id": "fold1",
            "folder_name": "Quizzes",
            "folder_path": "/drives/D/root:/Quizzes",
            "display_name": "Team Quizzes",
            "is_active": True,
        }
    )
    assert add_res.status_code == 200
    assert add_res.json()["folder"]["folder_name"] == "Quizzes"

    # 3. List allowed folders
    list_res = api_client.get("/api/v1/sharepoint/admin/allowed-folders?drive_id=D", headers=headers)
    assert list_res.status_code == 200
    folders = list_res.json()["folders"]
    assert len(folders) == 1
    assert folders[0]["folder_id"] == "fold1"
    assert folders[0]["display_name"] == "Team Quizzes"

    # 4. Admin browse now shows Quizzes marked as is_allowed: True
    res2 = api_client.get("/api/v1/sharepoint/admin/browse?drive_id=D", headers=headers)
    quizzes_f = next(f for f in res2.json()["folders"] if f["id"] == "fold1")
    assert quizzes_f["is_allowed"] is True
    admin_f = next(f for f in res2.json()["folders"] if f["id"] == "fold2")
    assert admin_f["is_allowed"] is False

    # 5. Delete from allowed folders
    del_res = api_client.delete(f"/api/v1/sharepoint/admin/allowed-folders/fold1?drive_id=D", headers=headers)
    assert del_res.status_code == 200

    list_res2 = api_client.get("/api/v1/sharepoint/admin/allowed-folders?drive_id=D", headers=headers)
    assert len(list_res2.json()["folders"]) == 0


@pytest.mark.anyio
async def test_quizmaster_scope_enforcement_with_db(db_session, monkeypatch):
    """When a folder is allowed in DB, quizmaster browse and import are strictly confined to it."""
    # Add Quizzes to DB allowed folders
    db_folder = SharePointAllowedFolder(
        drive_id="D",
        folder_id="fold1",
        folder_name="Quizzes",
        folder_path="/drives/D/root:/Quizzes",
        display_name="Quizzes",
        is_active=True,
    )
    db_session.add(db_folder)
    db_session.commit()

    sp_client = make_test_client(mock_graph_handler)

    # 1. scope_roots returns the DB folder
    roots = await importer.scope_roots(sp_client, "D", db=db_session)
    assert len(roots) == 1
    assert roots[0]["id"] == "fold1"

    # 2. effective_folder resolves root to fold1
    eff = await importer.effective_folder(sp_client, "D", None, db=db_session)
    assert eff == "fold1"

    # 3. Trying to access Admin_Finance folder (fold2) throws ValueError
    with pytest.raises(ValueError, match="outside"):
        await importer.effective_folder(sp_client, "D", "fold2", db=db_session)

    # 4. Plan inside allowed folder succeeds
    plan = await importer.plan_import(
        db_session,
        sp_client,
        importer.Selection(
            drive_id="D",
            items=[importer.ItemRef(id="f_q1", kind="file")],
        ),
    )
    assert plan["total_found"] == 1
    assert plan["files"][0]["name"] == "Round1.pptx"

    # 5. Plan for a file outside the allowed folder (f_fin in fold2) raises ValueError
    with pytest.raises(ValueError, match="outside"):
        await importer.plan_import(
            db_session,
            sp_client,
            importer.Selection(
                drive_id="D",
                items=[importer.ItemRef(id="f_fin", kind="file")],
            ),
        )


def test_admin_search_files_and_folders(api_client, monkeypatch):
    """Admin keyword search queries SharePoint and returns matching files and folders with allowed status."""
    monkeypatch.setattr(settings, "SHAREPOINT_ADMIN_PASSWORD", "secret123")
    token = create_admin_token()
    headers = {"x-admin-token": token}

    # 1. Search without auth fails 401
    unauth = api_client.get("/api/v1/sharepoint/admin/search?drive_id=D&q=Round1")
    assert unauth.status_code == 401

    from backend.app.models.auth import AuthUser
    from backend.app.services.auth.dependencies import require_admin
    app.dependency_overrides[require_admin] = lambda: AuthUser(id="adm1", display_name="Admin", role="admin", status="active", provider="microsoft")

    # 2. Search with auth returns files and folders
    res = api_client.get("/api/v1/sharepoint/admin/search?drive_id=D&q=Round1", headers=headers)
    assert res.status_code == 200
    data = res.json()
    assert data["query"] == "Round1"
    assert len(data["files"]) == 1
    assert data["files"][0]["name"] == "Round1.pptx"
    assert data["files"][0]["parent_folder_id"] == "fold1"
    assert data["files"][0]["parent_is_allowed"] is False
    assert len(data["folders"]) == 1
    assert data["folders"][0]["name"] == "Quizzes"

    # 3. Save fold1 as allowed, then search again: parent_is_allowed is now True
    api_client.post(
        "/api/v1/sharepoint/admin/allowed-folders",
        json={
            "drive_id": "D",
            "folder_id": "fold1",
            "folder_name": "Quizzes",
            "folder_path": "/drives/D/root:/Quizzes",
            "is_active": True,
        },
        headers=headers,
    )
    res2 = api_client.get("/api/v1/sharepoint/admin/search?drive_id=D&q=Round1", headers=headers)
    assert res2.status_code == 200
    data2 = res2.json()
    assert data2["files"][0]["parent_is_allowed"] is True


@pytest.mark.anyio
async def test_subfolder_inheritance_and_access(api_client, db_session, monkeypatch):
    """When a top-level folder like Quizzes is allowed, all its subfolders inherit access,
    both in Quizmaster browsing/import and in Admin explore views."""
    from backend.app.models.auth import AuthUser
    from backend.app.services.auth.dependencies import require_admin
    app.dependency_overrides[require_admin] = lambda: AuthUser(id="adm1", display_name="Admin", role="admin", status="active", provider="microsoft")
    monkeypatch.setattr(settings, "SHAREPOINT_ADMIN_PASSWORD", "secret123")
    token = create_admin_token()
    headers = {"x-admin-token": token}

    # Add Quizzes to DB allowed folders
    db_folder = SharePointAllowedFolder(
        drive_id="D",
        folder_id="fold1",
        folder_name="Quizzes",
        folder_path="Quizzes",  # relative path as stored in DB
        display_name="Quizzes",
        is_active=True,
    )
    db_session.add(db_folder)
    db_session.commit()

    sp_client = make_test_client(mock_graph_handler)

    # 1. Effective folder for subfolder 'fold1_sub1' inside Quizzes MUST SUCCEED (not raise outside)
    eff = await importer.effective_folder(sp_client, "D", "fold1_sub1", db=db_session)
    assert eff == "fold1_sub1"

    # 2. Effective folder for outside folder 'fold2' (Admin_Finance) MUST FAIL
    with pytest.raises(ValueError, match="outside"):
        await importer.effective_folder(sp_client, "D", "fold2", db=db_session)

    # 3. Admin browse inside Quizzes shows subfolder marked as allowed and inherited
    res = api_client.get("/api/v1/sharepoint/admin/browse?drive_id=D&folder_id=fold1", headers=headers)
    assert res.status_code == 200
    data = res.json()
    sub = next(f for f in data["folders"] if f["id"] == "fold1_sub1")
    assert sub["is_allowed"] is True
    assert sub["is_inherited"] is True
    assert sub["inherited_from"] == "Quizzes"


def test_browse_auto_paginates_large_folders(api_client, db_session, monkeypatch):
    """Both /browse and /admin/browse follow @odata.nextLink pages automatically so folders past item 200 show up."""
    from backend.app.models.auth import AuthUser
    from backend.app.services.auth.dependencies import require_admin
    app.dependency_overrides[require_admin] = lambda: AuthUser(
        id="adm1", display_name="Admin", role="admin", status="active", provider="microsoft"
    )
    monkeypatch.setattr(settings, "SHAREPOINT_ADMIN_PASSWORD", "secret123")
    headers = {"x-admin-token": create_admin_token()}

    class _PagedClient:
        GRAPH_BASE = "https://graph.microsoft.com/v1.0"

        async def get_item_by_path(self, drive_id, path):
            return {"id": "root", "name": path}

        async def list_children(self, drive_id, item_id=None, next_url=None):
            if next_url == "https://graph.microsoft.com/v1.0/drives/D/root/children?page=2":
                return {
                    "items": [
                        {"id": "f_z", "name": "Zonal Finals", "folder": {"childCount": 3}, "parentReference": {"path": "/drives/D/root:"}},
                        {"id": "f_u", "name": "Uber Quiz", "folder": {"childCount": 1}, "parentReference": {"path": "/drives/D/root:"}},
                    ],
                    "next": None,
                }
            return {
                "items": [
                    {"id": "f_t", "name": "Teach for India (TFI) Quiz", "folder": {"childCount": 2}, "parentReference": {"path": "/drives/D/root:"}},
                    {"id": "f_a", "name": "Alpha Quiz", "folder": {"childCount": 4}, "parentReference": {"path": "/drives/D/root:"}},
                ],
                "next": "https://graph.microsoft.com/v1.0/drives/D/root/children?page=2",
            }

    monkeypatch.setattr("backend.app.routers.sharepoint.get_sharepoint_client", lambda: _PagedClient())

    admin_res = api_client.get("/api/v1/sharepoint/admin/browse?drive_id=D", headers=headers)
    assert admin_res.status_code == 200
    admin_data = admin_res.json()
    assert [f["name"] for f in admin_data["folders"]] == [
        "Alpha Quiz",
        "Teach for India (TFI) Quiz",
        "Uber Quiz",
        "Zonal Finals",
    ]
    assert admin_data["next_url"] is None

    db_session.add(
        SharePointAllowedFolder(
            drive_id="D",
            folder_id="root_fold",
            folder_name="Quizzes",
            folder_path="Quizzes",
            display_name="Quizzes",
            is_active=True,
        )
    )
    db_session.commit()

    browse_res = api_client.get("/api/v1/sharepoint/browse?drive_id=D&folder_id=root_fold", headers=headers)
    assert browse_res.status_code == 200
    browse_data = browse_res.json()
    assert [f["name"] for f in browse_data["folders"]] == [
        "Alpha Quiz",
        "Teach for India (TFI) Quiz",
        "Uber Quiz",
        "Zonal Finals",
    ]
    assert browse_data["next_url"] is None


def test_sharepoint_file_created_date_and_backfill(api_client, db_session, monkeypatch):
    """candidate_from_item captures createdDateTime and /files/backfill-created populates existing rows."""
    from backend.app.models.sharepoint import SharePointFile

    cand = importer.candidate_from_item(
        {
            "id": "sp_item_1",
            "name": "Sample.pptx",
            "size": 1024,
            "createdDateTime": "2023-08-15T10:30:00Z",
            "lastModifiedDateTime": "2024-01-10T12:00:00Z",
        },
        "D",
    )
    assert cand["sp_created_at"] is not None
    assert cand["sp_created_at"].year == 2023

    row = SharePointFile(
        id="sp_item_legacy",
        name="Legacy.pptx",
        drive_id="D",
        file_size_bytes=2048,
        sync_status="COMPLETED",
        sp_created_at=None,
    )
    db_session.add(row)
    db_session.commit()

    class _CreatedClient:
        is_configured = True

        async def get_item(self, drive_id, item_id):
            return {"id": item_id, "createdDateTime": "2022-05-01T08:00:00Z"}

    monkeypatch.setattr("backend.app.routers.sharepoint.get_sharepoint_client", lambda: _CreatedClient())

    bf_res = api_client.post("/api/v1/sharepoint/files/backfill-created")
    assert bf_res.status_code == 200
    assert bf_res.json()["updated"] == 1
    assert bf_res.json()["remaining"] == 0

    files_res = api_client.get("/api/v1/sharepoint/files?imported_only=true")
    assert files_res.status_code == 200
    f_row = next(f for f in files_res.json()["files"] if f["id"] == "sp_item_legacy")
    assert f_row["sp_created_at"].startswith("2022-05-01T08:00:00")


def test_browse_marks_root_folders_and_subfolder_import_counts(api_client, db_session, monkeypatch):
    """Root scope folders have is_root=True, and indexed subfolders report imported_count & not_imported_count."""
    from backend.app.models.auth import AuthUser
    from backend.app.models.sharepoint import SharePointFile
    from backend.app.models.sharepoint_index import SharePointIndexItem
    from backend.app.services.auth.dependencies import require_admin

    app.dependency_overrides[require_admin] = lambda: AuthUser(
        id="adm1", display_name="Admin", role="admin", status="active", provider="microsoft"
    )
    monkeypatch.setattr(settings, "SHAREPOINT_ADMIN_PASSWORD", "secret123")
    headers = {"x-admin-token": create_admin_token()}

    db_session.add_all([
        SharePointAllowedFolder(
            drive_id="D", folder_id="r1", folder_name="Quizzes", folder_path="Quizzes", is_active=True
        ),
        SharePointAllowedFolder(
            drive_id="D", folder_id="r2", folder_name="QShala School", folder_path="QShala School", is_active=True
        ),
        SharePointIndexItem(id="sub1", drive_id="D", parent_id="r1", name="Subfolder A", is_folder=True),
        SharePointIndexItem(id="f1", drive_id="D", parent_id="sub1", name="Deck1.pptx", is_folder=False, ext=".pptx"),
        SharePointIndexItem(id="f2", drive_id="D", parent_id="sub1", name="Deck2.pptx", is_folder=False, ext=".pptx"),
        SharePointFile(id="f1", name="Deck1.pptx", drive_id="D", sync_status="COMPLETED"),
    ])
    db_session.commit()

    class _BrowseClient:
        GRAPH_BASE = "https://graph.microsoft.com/v1.0"

        async def list_children(self, drive_id, item_id=None, next_url=None):
            return {
                "items": [
                    {"id": "sub1", "name": "Subfolder A", "folder": {"childCount": 2}},
                ],
                "next": None,
            }

    monkeypatch.setattr("backend.app.routers.sharepoint.get_sharepoint_client", lambda: _BrowseClient())

    # 1. Parent Library root with >1 allowed root marks is_root=True
    root_res = api_client.get("/api/v1/sharepoint/browse?drive_id=D", headers=headers)
    assert root_res.status_code == 200
    root_folders = root_res.json()["folders"]
    assert all(f["is_root"] is True for f in root_folders)

    # 2. Inside Quizzes, Subfolder A is not a root and reports 1 imported, 1 not imported
    sub_res = api_client.get("/api/v1/sharepoint/browse?drive_id=D&folder_id=r1", headers=headers)
    assert sub_res.status_code == 200
    sub = sub_res.json()["folders"][0]
    assert sub["is_root"] is False
    assert sub["imported_count"] == 1
    assert sub["not_imported_count"] == 1
