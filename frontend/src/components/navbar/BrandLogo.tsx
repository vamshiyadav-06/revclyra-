import { Link } from 'react-router-dom';
import { BRAND_NAME, brandMark } from '../../brand';

const sizes = {
  sm: 'size-7',
  md: 'size-8',
  lg: 'size-10',
  xl: 'size-12 md:size-14',
};

export function BrandMark({ className = 'size-8' }: { className?: string }) {
  return <img src={brandMark} alt="" className={`${className} shrink-0 object-contain`} />;
}

export function BrandWordmark({ className = '' }: { className?: string }) {
  return <span className={`product-brand-wordmark ${className}`}>{BRAND_NAME}</span>;
}

interface BrandLogoProps {
  compact?: boolean;
  size?: keyof typeof sizes;
  to?: string;
}

export function BrandLogo({ compact = false, size = 'md', to = '/' }: BrandLogoProps) {
  return (
    <Link className="brand" to={to} aria-label={`${BRAND_NAME} home`}>
      <BrandMark className={sizes[size]} />
      {!compact && <BrandWordmark />}
    </Link>
  );
}
