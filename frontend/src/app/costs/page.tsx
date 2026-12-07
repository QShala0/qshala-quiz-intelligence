'use client';

import { AdminOnly } from '@/context/AuthContext';
import CostsLedger from '@/components/CostsLedger';

export default function CostsPage() {
  return (
    <AdminOnly
      fallback={<div className="mx-auto max-w-xl px-4 py-16 text-center text-[14px] text-slate-500">Operating costs are visible to admins only.</div>}
    >
      <CostsLedger />
    </AdminOnly>
  );
}
