import type { RefObject } from 'react';
import { Link } from 'react-router-dom';
import { PanelLeftClose, PanelLeftOpen, X } from 'lucide-react';
import logoDarkText from '../../../assets/clyptusap-logo-darktext.png';
import logoWhiteText from '../../../assets/clyptusap-logo.png';
import iconOnly from '../../../assets/clyptusap-icon.png';

interface AdminBrandProps {
  /** Where the logo leads, and its accessible name ("Clyptus Super Admin home"). */
  home: string;
  homeLabel: string;
  compact: boolean;
  onToggleCompact: () => void;
  /** The close button: closes the mobile drawer. */
  onClose: () => void;
  /** Run when the logo link is followed; defaults to onClose. */
  onNavigate?: () => void;
  closeRef?: RefObject<HTMLButtonElement | null>;
  /** Show a hover tooltip on the collapse button (the Super Admin shell has one). */
  compactTooltip?: boolean;
}

/** The sidebar header shared by the Super Admin and Organisation Admin shells: logo, collapse and close. */
export function AdminBrand({
  home, homeLabel, compact, onToggleCompact, onClose, onNavigate, closeRef, compactTooltip = false,
}: AdminBrandProps) {
  return (
    <div className="adm-brand">
      <Link to={home} className="adm-brand-link" aria-label={homeLabel} onClick={onNavigate ?? onClose}>
        <img src={logoDarkText} alt="Clyptus" className="adm-brand-full adm-brand-light" />
        <img src={logoWhiteText} alt="Clyptus" className="adm-brand-full adm-brand-dark" />
        <img src={iconOnly} alt="Clyptus" className="adm-brand-icon" />
      </Link>
      <button
        type="button"
        className="adm-icon-btn adm-compact-btn"
        aria-pressed={compact}
        aria-label={compact ? 'Expand sidebar' : 'Collapse sidebar to icons'}
        title={compactTooltip ? (compact ? 'Expand sidebar' : 'Collapse sidebar') : undefined}
        onClick={onToggleCompact}
      >
        {compact ? <PanelLeftOpen size={18} aria-hidden="true" /> : <PanelLeftClose size={18} aria-hidden="true" />}
      </button>
      <button ref={closeRef} type="button" className="adm-icon-btn adm-sidebar-close" aria-label="Close navigation" onClick={onClose}>
        <X size={18} aria-hidden="true" />
      </button>
    </div>
  );
}
