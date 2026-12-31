'use client';

import { Suspense } from 'react';
import NeedsReviewShell from '../../../components/review/NeedsReviewShell';
import VaultQuestionsView from '../../../components/knowledge-base/VaultQuestionsView';

export default function ReviewQuestionsPage() {
  return (
    <NeedsReviewShell>
      <Suspense fallback={<div className="p-8 text-center text-slate-400">Loading...</div>}>
        <VaultQuestionsView mode="review" />
      </Suspense>
    </NeedsReviewShell>
  );
}
