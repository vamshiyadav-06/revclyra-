// Keep the existing utility names for accent fills and tints. Use text-accent-text for body text.
const brandOrange = {
  50: 'color-mix(in srgb, var(--orange) 6%, var(--surface))',
  100: 'var(--orange-soft)',
  200: 'color-mix(in srgb, var(--orange) 30%, var(--surface))',
  300: 'color-mix(in srgb, var(--orange) 45%, var(--surface))',
  400: 'color-mix(in srgb, var(--orange) 72%, white)',
  500: 'var(--orange)',
  600: 'var(--orange-dark)',
  700: 'var(--orange-text)',
  800: 'var(--orange-text)',
  900: 'color-mix(in srgb, var(--orange) 45%, var(--paper))',
  950: 'var(--orange-soft)',
};

/** @type {import('tailwindcss').Config} */
export default {
  darkMode: 'class',
  content: [
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
  ],
  theme: {
    extend: {
      colors: {
        orange: brandOrange,
        sap: brandOrange,
      },
      fontFamily: {
        sans: ['"DM Sans"', 'Inter', 'system-ui', 'sans-serif'],
        mono: ['"JetBrains Mono"', 'ui-monospace', 'monospace'],
      },
    },
  },
  plugins: [],
}
