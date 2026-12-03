/**
 * Hero — the Granite CRAG branded marketing header: the CRAG mark + wordmark
 * lockup (the same transparent cube mark the sidebar uses, set large), the
 * tagline and the subtitle. Purely presentational. The float/glow/hover
 * animations live in styles/unified-extras.css (`.dash-brand-hero*`); this
 * component only owns layout.
 */

import {
  heroWrap,
  heroLockup,
  heroMark,
  heroWordmark,
  heroWordmarkDim,
  heroTitle,
  heroTitleAccent,
  heroSubtitle,
} from '../styles';

export function Hero() {
  return (
    <header className="animate-fade-in-up" style={heroWrap}>
      {/*
        Two-layer structure:
          .dash-brand-hero-wrap → outer; owns the hover 3D rotate
          .dash-brand-hero      → inner; owns the glow + float animation
        Separate elements prevent the hover transform and the float transform
        from fighting over the same CSS property.
      */}
      <div className="dash-brand-hero-wrap">
        <div className="dash-brand-hero" style={heroLockup} role="img" aria-label="Granite CRAG">
          <picture>
            <source srcSet="/crag-mark.webp" type="image/webp" />
            <img src="/crag-mark.png" alt="" width={96} height={96} decoding="async" style={heroMark} />
          </picture>
          <span style={heroWordmark} aria-hidden="true">
            <span style={heroWordmarkDim}>GRANITE</span> CRAG
          </span>
        </div>
      </div>

      <h1 className="animate-fade-in-up animation-delay-200" style={heroTitle}>
        <span style={heroTitleAccent}>Distributed</span> Voice Infrastructure.{' '}
        <br />
        Built for the Enterprise.
      </h1>

      <p className="animate-fade-in-up animation-delay-400" style={heroSubtitle}>
        Port your numbers. Configure your rules. Route every call through
        carrier-grade infrastructure with automatic failover across three
        availability zones.
      </p>
    </header>
  );
}
