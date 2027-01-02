'use client';

import { Suspense, useEffect } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import VaultQuestionsView from '../../components/knowledge-base/VaultQuestionsView';

function KnowledgeBaseRouteContent() {
  const searchParams = useSearchParams();
  const router = useRouter();
  const tab = searchParams.get('tab');

  useEffect(() => {
    if (tab === 'review') {
      router.replace('/review/questions');
    }
  }, [tab, router]);

  if (tab === 'review') {
    return <div className="p-8 text-center text-slate-400">Redirecting to Needs Review…</div>;
  }

  return <VaultQuestionsView mode="vault" />;
}

export default function KnowledgeBasePage() {
  return (
    <Suspense fallback={<div className="p-8 text-center text-slate-400">Loading...</div>}>
      <KnowledgeBaseRouteContent />
    </Suspense>
  );
}
