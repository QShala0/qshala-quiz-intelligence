'use client';

import { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import {
  Home,
  BookOpen,
  Sparkles,
  FileText,
  UploadCloud,
  ShieldAlert,
  Settings,
  PanelLeftClose,
  PanelLeftOpen,
} from 'lucide-react';
import { useSidebar } from '../context/SidebarContext';
import { useAuth } from '../context/AuthContext';
import { api } from '../lib/api';
import { Logo, QT, useToast } from './ui';
import Confetti from './ui/Confetti';

// QT's one-liners: shown when you click the logo while already on the dashboard.
const QUIPS = [
  "Meow-ve over, I'm quizzing.",
  'Curiosity did not kill this cat.',
  'Paws for thought…',
  'I have a purr-fect question for you.',
  'Fur-tunately, the answer is in the vault.',
  'Ask me anything. Well, mostly quiz things.',
];

export interface NavSubItem {
  label: string;
  href: string;
  icon: typeof Home;
}

export interface NavItem {
  label: string;
  href: string;
  icon: typeof Home;
  children?: NavSubItem[];
}

export const NAV_ITEMS: NavItem[] = [
  { label: 'Dashboard', href: '/', icon: Home },
  { label: 'Questions', href: '/knowledge-base', icon: BookOpen },
  { label: 'Create Quiz', href: '/generate', icon: Sparkles },
  { label: 'Generated Quizzes', href: '/quizzes', icon: FileText },
  {
    label: 'Import',
    href: '/uploads',
    icon: UploadCloud,
    children: [{ label: 'Needs Review', href: '/review', icon: ShieldAlert }],
  },
  { label: 'Settings', href: '/settings', icon: Settings },
];

export default function Sidebar() {
  const pathname = usePathname();
  const { isCollapsed, toggleSidebar } = useSidebar();
  const { user } = useAuth();
  const toast = useToast();
  const quipIndex = useRef(0);
  const [clickCount, setClickCount] = useState(0);
  const [showConfetti, setShowConfetti] = useState(false);
  const [heldDecksCount, setHeldDecksCount] = useState<number>(0);

  useEffect(() => {
    if (!user) return;
    let active = true;
    const controller = new AbortController();
    const refresh = () => {
      api
        .getNeedsReviewCounts(controller.signal)
        .then((counts) => {
          if (active) setHeldDecksCount(counts.held_decks_count || 0);
        })
        .catch(() => {
          /* Best-effort nav badge */
        });
    };
    refresh();
    window.addEventListener('qshala:review-counts-changed', refresh);
    return () => {
      active = false;
      controller.abort();
      window.removeEventListener('qshala:review-counts-changed', refresh);
    };
  }, [user]);

  const badgeCount = user ? heldDecksCount : 0;

  const handleLogoClick = (e: React.MouseEvent) => {
    const next = clickCount + 1;
    setClickCount(next);
    if (next >= 5) {
      setClickCount(0);
      setShowConfetti(true);
      toast.success('Purr-fect! You found the secret paw celebration! 🐾', { celebrate: true });
      setTimeout(() => setShowConfetti(false), 2200);
    } else if (pathname === '/') {
      e.preventDefault();
      toast.info(QUIPS[quipIndex.current++ % QUIPS.length]);
    }
  };

  return (
    <aside
      className={`fixed inset-y-0 left-0 z-30 flex flex-col border-r border-slate-200 bg-white transition-all duration-300 ease-in-out ${
        isCollapsed ? 'w-16' : 'w-52'
      }`}
    >
      {/* Brand header */}
      <div className={`flex h-16 items-center ${isCollapsed ? 'justify-center px-2' : 'justify-between px-4'}`}>
        <div className="relative flex items-center">
          <Link
            href="/"
            className="flex items-center shrink-0"
            title="QShala"
            aria-label="QShala home"
            onClick={handleLogoClick}
          >
            <Logo collapsed={isCollapsed} />
          </Link>

          {showConfetti && (
            <div className="absolute top-2 left-6 pointer-events-none z-50">
              <Confetti pieces={24} />
            </div>
          )}
        </div>

        {!isCollapsed && (
          <button
            onClick={toggleSidebar}
            type="button"
            className="flex h-7 w-7 items-center justify-center rounded-lg text-slate-500 transition-colors hover:bg-amber-100/50 hover:text-slate-900"
            title="Collapse sidebar (Ctrl+B)"
            aria-label="Collapse sidebar"
          >
            <PanelLeftClose className="h-4 w-4" />
          </button>
        )}
      </div>

      {/* Navigation */}
      <nav className={`flex-1 space-y-1 py-4 pb-4 ${isCollapsed ? 'px-2' : 'px-3'}`} aria-label="Main">
        {NAV_ITEMS.map((item) => {
          const Icon = item.icon;
          const isDirectActive =
            item.href === '/' ? pathname === '/' : pathname === item.href || pathname.startsWith(`${item.href}/`);
          const hasActiveChild = Boolean(
            item.children?.some((c) => pathname === c.href || pathname.startsWith(`${c.href}/`)),
          );
          const isParentHighlight = isDirectActive || hasActiveChild;

          return (
            <div key={item.href} className="space-y-1">
              <Link
                href={item.href}
                title={isCollapsed ? item.label : undefined}
                aria-current={isDirectActive ? 'page' : undefined}
                className={`group flex items-center rounded-xl border transition-all ${
                  isCollapsed ? 'h-10 w-full justify-center px-0' : 'gap-2.5 px-3 py-2 text-[13.5px] whitespace-nowrap'
                } ${
                  isDirectActive
                    ? 'border-amber-400 bg-amber-100/70 font-bold text-slate-900 shadow-xs'
                    : hasActiveChild
                      ? 'border-amber-200/80 bg-amber-50/70 font-semibold text-slate-900'
                      : 'border-transparent font-medium text-slate-700 hover:bg-amber-50 hover:text-slate-900'
                }`}
              >
                <Icon
                  className={`h-4 w-4 shrink-0 transition-transform group-hover:scale-105 ${
                    isParentHighlight ? 'text-slate-900' : 'text-slate-500 group-hover:text-slate-900'
                  }`}
                />
                {!isCollapsed && <span className="truncate">{item.label}</span>}
              </Link>

              {item.children && item.children.length > 0 && (
                <div
                  className={
                    isCollapsed
                      ? 'flex flex-col items-center gap-1'
                      : 'ml-4 border-l-2 border-[#E9DFC9] pl-2.5 space-y-1'
                  }
                >
                  {item.children.map((sub) => {
                    const SubIcon = sub.icon;
                    const isSubActive = pathname === sub.href || pathname.startsWith(`${sub.href}/`);
                    return (
                      <Link
                        key={sub.href}
                        href={sub.href}
                        title={isCollapsed ? `${item.label} — ${sub.label}` : undefined}
                        aria-current={isSubActive ? 'page' : undefined}
                        className={`group flex items-center rounded-lg border transition-all ${
                          isCollapsed
                            ? 'h-8 w-8 justify-center px-0'
                            : 'gap-2 px-2.5 py-1.5 text-[12.5px] whitespace-nowrap'
                        } ${
                          isSubActive
                            ? 'border-amber-400 bg-amber-100/70 font-bold text-slate-900 shadow-xs'
                            : 'border-transparent font-medium text-slate-600 hover:bg-amber-50 hover:text-slate-900'
                        }`}
                      >
                        <SubIcon
                          className={`h-3.5 w-3.5 shrink-0 transition-transform group-hover:scale-105 ${
                            isSubActive ? 'text-slate-900' : 'text-slate-500 group-hover:text-slate-900'
                          }`}
                        />
                        {!isCollapsed && (
                          <>
                            <span className="truncate">{sub.label}</span>
                            {sub.href === '/review' && badgeCount > 0 && (
                              <span
                                className="ml-auto rounded-full bg-amber-200 px-1.5 py-0.5 text-[10px] font-bold leading-none text-amber-950"
                                data-testid="nav-held-decks-badge"
                              >
                                {badgeCount}
                              </span>
                            )}
                          </>
                        )}
                        {isCollapsed && sub.href === '/review' && badgeCount > 0 && (
                          <span className="sr-only" data-testid="nav-held-decks-badge">
                            {badgeCount}
                          </span>
                        )}
                      </Link>
                    );
                  })}
                </div>
              )}
            </div>
          );
        })}
      </nav>

      {isCollapsed && (
        <div className="flex justify-center pb-3">
          <button
            onClick={toggleSidebar}
            type="button"
            className="flex h-8 w-8 items-center justify-center rounded-lg text-slate-500 transition-colors hover:bg-amber-100/50 hover:text-slate-900"
            title="Expand sidebar (Ctrl+B)"
            aria-label="Expand sidebar"
          >
            <PanelLeftOpen className="h-4 w-4" />
          </button>
        </div>
      )}
    </aside>
  );
}
