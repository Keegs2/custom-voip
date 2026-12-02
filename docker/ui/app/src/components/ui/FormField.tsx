import { type InputHTMLAttributes, type SelectHTMLAttributes, type TextareaHTMLAttributes } from 'react';
import { cn } from '../../utils/cn';

interface FormFieldBaseProps {
  label: string;
  hint?: string;
  error?: string;
  required?: boolean;
  className?: string;
  /** Wraps the field in a full-span grid cell */
  fullWidth?: boolean;
}

type InputFieldProps = FormFieldBaseProps &
  InputHTMLAttributes<HTMLInputElement> & {
    as?: 'input';
  };

type SelectFieldProps = FormFieldBaseProps &
  SelectHTMLAttributes<HTMLSelectElement> & {
    as: 'select';
    children: React.ReactNode;
  };

type TextareaFieldProps = FormFieldBaseProps &
  TextareaHTMLAttributes<HTMLTextAreaElement> & {
    as: 'textarea';
  };

type FormFieldProps = InputFieldProps | SelectFieldProps | TextareaFieldProps;

const controlBase = [
  'text-sm px-3 py-2 rounded-lg w-full h-9',
  'border border-[color:var(--t-line)] bg-[color:var(--t-surface-raised)] text-[color:var(--t-text)]',
  'outline-none transition-all duration-150',
  'focus:border-[color:var(--t-accent-line)] focus:shadow-[0_0_0_3px_color-mix(in srgb, var(--t-accent) 20%, transparent)]',
  'placeholder:text-[color:var(--t-text-faint)]',
  'disabled:opacity-50 disabled:cursor-not-allowed',
].join(' ');

const labelBase = 'text-[0.68rem] font-bold text-[color:var(--t-text-faint)] uppercase tracking-[0.8px]';

export function FormField(props: FormFieldProps) {
  const { label, hint, error, required, className, fullWidth, as = 'input', ...rest } = props;

  const id = (rest as { id?: string }).id ?? label.toLowerCase().replace(/\s+/g, '-');

  return (
    <div className={cn('flex flex-col gap-2', fullWidth && 'col-span-2', className)}>
      <label htmlFor={id} className={labelBase}>
        {label}
        {required && <span className="text-red-400 ml-0.5">*</span>}
      </label>

      {as === 'select' ? (
        <select
          id={id}
          className={cn(controlBase, 'cursor-pointer h-9')}
          {...(rest as SelectHTMLAttributes<HTMLSelectElement>)}
        >
          {(props as SelectFieldProps).children}
        </select>
      ) : as === 'textarea' ? (
        <textarea
          id={id}
          className={cn(controlBase, 'resize-y min-h-[80px] h-auto py-2')}
          {...(rest as TextareaHTMLAttributes<HTMLTextAreaElement>)}
        />
      ) : (
        <input
          id={id}
          className={cn(controlBase, error && 'border-red-500/60 focus:shadow-[0_0_0_3px_color-mix(in srgb, var(--t-danger-solid) 20%, transparent)]')}
          {...(rest as InputHTMLAttributes<HTMLInputElement>)}
        />
      )}

      {hint && !error && (
        <p className="text-xs text-[color:var(--t-text-faint)]">{hint}</p>
      )}
      {error && (
        <p className="text-xs text-red-400">{error}</p>
      )}
    </div>
  );
}
