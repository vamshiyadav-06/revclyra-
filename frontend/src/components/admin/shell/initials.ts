/** Avatar initials: "Super Admin" → "SA"; "admin@x.com" → "AD"; one word → its first two letters. */
export function initialsFor(nameOrEmail: string): string {
  const source = nameOrEmail.trim();
  if (!source) return 'SA';
  if (source.includes('@')) return source.slice(0, 2).toUpperCase();
  const words = source.split(/\s+/).filter(Boolean);
  return (words.length > 1 ? words[0][0] + words[1][0] : words[0].slice(0, 2)).toUpperCase();
}
