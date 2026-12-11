import React from 'react';
import { ArrowUpRight } from 'lucide-react';
import { Link } from 'react-router-dom';
import { BrandLogo } from '../navbar/BrandLogo';
import { BRAND_NAME, BRAND_TAGLINE } from '../../brand';

// Read once when the page loads: a render must not depend on the clock (React purity).
const COPYRIGHT_YEAR = new Date().getFullYear();

export const Footer: React.FC = () => {
  return (
    <footer className="footer">
      <div className="footer-main">
        <div>
          <BrandLogo size="lg" />
          <p>{BRAND_TAGLINE}</p>
        </div>
        <div className="footer-links">
          <span>EXPLORE</span>
          <Link to="/features">Features</Link>
          <Link to="/how-it-works">How it works</Link>
          <a href="/#about">About {BRAND_NAME}</a>
          <a href="/#faq">FAQ</a>
        </div>
        <div className="footer-links">
          <span>GET STARTED</span>
          <Link to="/login">Sign in</Link>
          <Link to="/login">Ask {BRAND_NAME} <ArrowUpRight size={14} /></Link>
        </div>
      </div>
      <div className="footer-bottom">
        <span>© {COPYRIGHT_YEAR} {BRAND_NAME}</span>
        <span>SAP-focused · RAG-powered · Grounded in retrieved knowledge</span>
      </div>
    </footer>
  );
};
