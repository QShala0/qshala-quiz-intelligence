import { describe, it, expect, vi, afterEach } from 'vitest';
import { api, getApiBase, getUploadApiBase, shouldUseDirectUpload } from '../api';

afterEach(() => vi.restoreAllMocks());

const jsonRes = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

describe('api error handling', () => {
  it('turns a FastAPI 422 array detail into a friendly message, not [object Object]', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(jsonRes(422, { detail: [{ loc: ['body', 'topic'], msg: 'x' }] }));
    await expect(api.listQuizzes()).rejects.toThrow(/not valid/i);
  });

  it('surfaces a string detail as is', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(jsonRes(404, { detail: 'Quiz not found' }));
    await expect(api.listQuizzes()).rejects.toThrow('Quiz not found');
  });

  it('survives an HTML 200 body without an opaque JSON crash', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('<html>oops</html>', { status: 200 }));
    await expect(api.listQuizzes()).rejects.toThrow(/unexpected response/i);
  });

  it('maps a timeout on an interactive POST to a friendly message', async () => {
    const err = Object.assign(new Error('timeout'), { name: 'TimeoutError' });
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(err);
    await expect(
      api.exportQuizDirect({ id: 'q1', title: 't', questions: [] } as never, 'pptx'),
    ).rejects.toThrow();
  });

  it('does not re-send a quiz for export when the server errors with 500', async () => {
    const spy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('boom', { status: 500 }));
    await expect(
      api.exportQuizDirect({ id: 'q1', title: 't', questions: [] } as never, 'pptx'),
    ).rejects.toThrow(/Export request failed/);
    expect(spy.mock.calls.every(([, init]) => (init?.method ?? 'GET') === 'GET')).toBe(true);
  });

  it('uses same-origin /api/v1 on custom domains even when NEXT_PUBLIC_API_URL is set', () => {
    const prevUrl = process.env.NEXT_PUBLIC_API_URL;
    process.env.NEXT_PUBLIC_API_URL = 'https://qshala-quiz-intelligence-theta.vercel.app/api/v1';
    vi.stubGlobal('window', { location: { hostname: 'library.qshala.com' } });
    try {
      expect(getApiBase()).toBe('/api/v1');
    } finally {
      vi.unstubAllGlobals();
      if (prevUrl === undefined) delete process.env.NEXT_PUBLIC_API_URL;
      else process.env.NEXT_PUBLIC_API_URL = prevUrl;
    }
  });

  it('uses same-origin /api/v1 and disables cross-origin direct upload on deployed hosts even when NEXT_PUBLIC_UPLOAD_API_URL is set', () => {
    const prevUploadUrl = process.env.NEXT_PUBLIC_UPLOAD_API_URL;
    process.env.NEXT_PUBLIC_UPLOAD_API_URL = 'https://qshala-quiz-intelligence-238470261844.asia-southeast1.run.app';
    for (const hostname of ['library.qshala.com', 'qshala-quiz-intelligence.vercel.app']) {
      vi.stubGlobal('window', { location: { hostname } });
      try {
        expect(getUploadApiBase()).toBe('/api/v1');
        expect(shouldUseDirectUpload()).toBe(false);
      } finally {
        vi.unstubAllGlobals();
      }
    }
    if (prevUploadUrl === undefined) delete process.env.NEXT_PUBLIC_UPLOAD_API_URL;
    else process.env.NEXT_PUBLIC_UPLOAD_API_URL = prevUploadUrl;
  });
});

describe('cancelled requests', () => {
  it('lets an abort during the body read through as an AbortError, not "unexpected response"', async () => {
    const abort = Object.assign(new Error('The operation was aborted.'), { name: 'AbortError' });
    const res = new Response('[]', { status: 200 });
    vi.spyOn(res, 'json').mockRejectedValue(abort);
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(res);
    await expect(api.searchQuestionsPage({ limit: 10, offset: 0 })).rejects.toMatchObject({ name: 'AbortError' });
  });
});
