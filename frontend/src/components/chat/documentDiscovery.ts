/** Client-side routing hint; the authenticated backend remains the authority for activation. */
export const isRfpCreationRequest = (content: string): boolean => {
  const text = content.trim();
  return /\b(create|draft|prepare|write|build|develop|generate)\b/i.test(text)
    && /\b(rfp|request for proposal)\b/i.test(text)
    && !/^\s*(what|how|why|when|who|where|should i|can you explain|explain|describe|tell me about|what is|how do i)\b/i.test(text);
};

/** Defensive mirror of the API's special-option normalization contract for legacy sessions. */
export const normalizeDiscoveryOptions = (options: string[] = []): string[] => {
  const seen = new Set<string>();
  const result: string[] = [];
  options.forEach((raw) => {
    const option = raw.trim();
    if (!option) return;
    const normalized = option.toLocaleLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
    const key = /^(other|something else|none of these|another option)\b/.test(normalized) ? 'other'
      : /^(not decided|undecided|not sure|unknown|to be determined|tbd)\b/.test(normalized) ? 'undecided'
        : /^(not applicable|n a|na)\b/.test(normalized) ? 'not_applicable' : normalized;
    if (seen.has(key)) return;
    seen.add(key);
    result.push(key === 'other' ? 'Other' : key === 'undecided' ? 'Not decided' : key === 'not_applicable' ? 'Not applicable' : option);
  });
  return result;
};

export const discoveryBatchIdentity = (sessionId: string, batchId: string | null | undefined, version: number): string =>
  `${sessionId}:${batchId || `legacy-version-${version}`}`;

export const approvedRfpPrompt = (requirements: Record<string, { value: unknown }>, originalRequest: string): string => {
  const facts = Object.entries(requirements).map(([key, item]) => `- ${key.replaceAll('_', ' ')}: ${String(item.value)}`).join('\n');
  return `Create a professional, evidence-grounded SAP BRIM Request for Proposal (RFP) as a Word document. Use the following user-approved customer requirements. Mark unresolved information as TBD, distinguish recommendations from requirements, and cite SAP technical statements using available evidence. Do not invent customer facts, costs, licensing, SAP capabilities, or regulatory obligations.\n\nApproved requirements:\n${facts}\n\nOriginal request:\n${originalRequest}`;
};
