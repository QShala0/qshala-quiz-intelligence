'use client';

import { useState, type ReactNode } from 'react';
import Button from '../ui/Button';
import Modal from '../ui/Modal';

export interface ReasonRequest {
  title: string;
  message: ReactNode;
  label: string;
  placeholder: string;
  confirmLabel: string;
  initial?: string;
  onConfirm: (reason: string) => void;
}

/** Asks for the reason that Admit and Defer must record. Give it a new `key` per request so the text starts fresh. */
export default function ReasonDialog({ request, onClose }: { request: ReasonRequest; onClose: () => void }) {
  const [reason, setReason] = useState(request.initial ?? '');
  const clean = reason.trim();
  const submit = () => {
    if (!clean) return;
    onClose();
    request.onConfirm(clean);
  };
  return (
    <Modal
      open
      onClose={onClose}
      title={request.title}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button disabled={!clean} onClick={submit}>{request.confirmLabel}</Button>
        </>
      }
    >
      <div className="space-y-4 text-[13.5px] text-[#4B5263]">
        <div>{request.message}</div>
        <label className="block space-y-1.5">
          <span className="font-bold text-[#1E222D]">{request.label}</span>
          <textarea
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            maxLength={1000}
            rows={3}
            placeholder={request.placeholder}
            className="w-full rounded-lg border border-[#D8CBB0] bg-[#FFFCF5] px-3 py-2 text-[13.5px] text-[#1E222D]"
          />
        </label>
      </div>
    </Modal>
  );
}
