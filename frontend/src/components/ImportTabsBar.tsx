'use client';

import { useEffect, useState } from 'react';
import Link from 'next/link';
import { Cloud, ShieldAlert, UploadCloud } from 'lucide-react';
import { api } from '../lib/api';

interface ImportTabsBarProps {
  activeTab: 'sharepoint' | 'local' | 'review';
  onSelectUploadTab?: (tab: 'sharepoint' | 'local') => void;
  hasActiveUpload?: boolean;
}

export default function ImportTabsBar({
  activeTab,
  onSelectUploadTab,
  hasActiveUpload = false,
}: ImportTabsBarProps) {
  const [heldDecksCount, setHeldDecksCount] = useState<number>(0);

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    const load = () => {
      api
        .getNeedsReviewCounts(controller.signal)
        .then((res) => {
          if (active) setHeldDecksCount(res.held_decks_count || 0);
        })
        .catch(() => {
          /* Best-effort count badge */
        });
    };
    load();
    window.addEventListener('qshala:review-counts-changed', load);
    return () => {
      active = false;
      controller.abort();
      window.removeEventListener('qshala:review-counts-changed', load);
    };
  }, []);

  const spClass = `flex items-center gap-2 px-4 py-2 rounded-lg text-[13.5px] font-semibold transition-all cursor-pointer ${
    activeTab === 'sharepoint'
      ? 'bg-white text-slate-900 shadow-sm'
      : 'text-slate-600 hover:text-slate-900'
  }`;

  const localClass = `flex items-center gap-2 px-4 py-2 rounded-lg text-[13.5px] font-semibold transition-all cursor-pointer ${
    activeTab === 'local'
      ? 'bg-white text-slate-900 shadow-sm'
      : 'text-slate-600 hover:text-slate-900'
  }`;

  const reviewClass = `flex items-center gap-2 px-4 py-2 rounded-lg text-[13.5px] font-semibold transition-all cursor-pointer ${
    activeTab === 'review'
      ? 'bg-white text-slate-900 shadow-sm'
      : 'text-slate-600 hover:text-slate-900'
  }`;

  return (
    <div className="inline-flex flex-wrap items-center gap-1.5 p-1 bg-slate-100 rounded-xl border border-slate-200/80 w-fit">
      {onSelectUploadTab ? (
        <button type="button" onClick={() => onSelectUploadTab('sharepoint')} className={spClass}>
          <Cloud className="h-4 w-4 text-blue-600" />
          <span>SharePoint Library</span>
        </button>
      ) : (
        <Link href="/uploads?tab=sharepoint" className={spClass}>
          <Cloud className="h-4 w-4 text-blue-600" />
          <span>SharePoint Library</span>
        </Link>
      )}

      {onSelectUploadTab ? (
        <button type="button" onClick={() => onSelectUploadTab('local')} className={localClass}>
          <UploadCloud className="h-4 w-4 text-blue-600" />
          <span>Upload Files</span>
          {hasActiveUpload && activeTab !== 'local' && (
            <span className="flex h-2 w-2 rounded-full bg-blue-600 animate-pulse ml-0.5" title="Deck processing on platform" />
          )}
        </button>
      ) : (
        <Link href="/uploads?tab=local" className={localClass}>
          <UploadCloud className="h-4 w-4 text-blue-600" />
          <span>Upload Files</span>
        </Link>
      )}

      <Link href="/review" className={reviewClass} aria-current={activeTab === 'review' ? 'page' : undefined}>
        <ShieldAlert className={`h-4 w-4 ${activeTab === 'review' ? 'text-amber-600' : 'text-amber-500'}`} />
        <span>Needs Review</span>
        {heldDecksCount > 0 && (
          <span className="rounded-full bg-amber-200 px-1.5 py-0.5 text-[10.5px] font-bold leading-none text-amber-950">
            {heldDecksCount}
          </span>
        )}
      </Link>
    </div>
  );
}
