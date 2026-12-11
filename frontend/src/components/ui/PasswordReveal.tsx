import { Eye, EyeOff } from 'lucide-react';

/** The eye button that sits inside a password field. `className` positions it for the surrounding form style. */
export function RevealButton({
  visible,
  onToggle,
  className = 'auth-reveal',
  label = 'password',
}: {
  visible: boolean;
  onToggle: () => void;
  className?: string;
  label?: string;
}) {
  return (
    <button
      type="button"
      className={className}
      onClick={onToggle}
      aria-label={`${visible ? 'Hide' : 'Show'} ${label}`}
      aria-pressed={visible}
    >
      {visible ? <EyeOff size={16} aria-hidden="true" /> : <Eye size={16} aria-hidden="true" />}
    </button>
  );
}
