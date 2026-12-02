import { type ReactNode } from 'react';
import { cn } from '../../utils/cn';

interface PageHeaderProps {
  title: ReactNode;
  subtitle?: string;
  /** Action buttons rendered in the top-right */
  actions?: ReactNode;
  className?: string;
}

export function PageHeader({ title, subtitle, actions, className }: PageHeaderProps) {
  // Spacing standard (see docs/FRONTEND_GLASS_REFACTOR.md §7): the header sits
  // flush with the layout's top offset (NO top margin of its own) and pushes the
  // first section down by exactly one section-gap (mb-8 = 32px). The hairline
  // divider uses a translucent-white glass rule (matches glassSurface's 1px
  // border) instead of an opaque line. `gap-2` (8px) is the control gap between
  // action buttons in the right-hand slot.
  return (
    <div
      className={cn(
        'flex items-start justify-between gap-4 flex-wrap',
        'mt-0 mb-8 pb-5 border-b border-white/10',
        className,
      )}
    >
      <div className="min-w-0">
        <h1 className="text-xl font-semibold tracking-tight text-[color:var(--t-text)] leading-tight">
          {title}
        </h1>
        {subtitle && (
          <p className="text-sm text-[color:var(--t-text-dim)] mt-1 max-w-[68ch]">{subtitle}</p>
        )}
      </div>
      {actions && (
        <div className="flex items-center gap-2 flex-wrap shrink-0">
          {actions}
        </div>
      )}
    </div>
  );
}
