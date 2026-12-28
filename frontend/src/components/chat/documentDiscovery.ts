// Mirror of backend/app/services/rfp_intent.py: keep the two in step so the browser and the API route alike.
const DOC = String.raw`(?:rfp|request\s+for\s+proposal|proposal|tender(?:\s+document)?|existing\s+document)`;
const CHANGED = String.raw`updated|revised|corrected|improved|modified|amended|edited|fixed|enhanced|rewritten|reworked|refined|completed|cleaned[-\s]up|polished|finali[sz]ed|redlined|marked[-\s]up|strengthened|expanded`;
const CHANGE_VERBS = String.raw`modify|update|revise|edit|change|add|insert|include|remove|delete|drop|replace|correct|fix|adjust|amend|improve|enhance|strengthen|refine|re-?write|redraft|rework|restructure|reorgani[sz]e|complete|fill\s+in|expand|extend|clarify|tighten|clean\s+up|de-?duplicate|consolidate|harmoni[sz]e|standardi[sz]e|polish|proofread|resolve|make`;
const DOC_TERM = new RegExp(String.raw`\b${DOC}\b`, 'i');
const EXISTING = new RegExp(String.raw`\b(?:the|this|that|these|my|our|your|attached|uploaded|enclosed|provided|shared|existing|current|original|previous|old|draft|above)\b(?:\s+[\w-]+){0,3}?\s+${DOC}\b`, 'i');
const CHANGED_TARGET = new RegExp(String.raw`\b(?:${CHANGED})\s+(?:[\w-]+\s+){0,2}?(?:version|copy|edition|draft|document|file|${DOC})\b`, 'i');
const TARGET_CHANGED = new RegExp(String.raw`\b${DOC}\b[\s,]+(?:to\s+be\s+|be\s+)?(?:${CHANGED})\b`, 'i');
const VERSION_OF = /\b(?:version|copy|edition)\s+of\b/i;
const INSTRUCTION = new RegExp(String.raw`(?:^|[.!;:,\n(]|\b(?:and|then|also|please|kindly|plus)\b|\b(?:can|could|would|will)\s+you\b|\bi\s+(?:want|need|would\s+like|'d\s+like)\s+you\s+to\b|\bhelp\s+me\b)\s*(?:please\s+|also\s+|then\s+|just\s+)?(?:${CHANGE_VERBS})\b`, 'i');
const NEW_RFP = new RegExp(String.raw`\b(?:create|draft|prepare|write|build|develop|generate|produce|make)\s+(?:me\s+)?(?:(?!(?:attached|uploaded|enclosed|existing|current|original|this|that|my|your)\b)[\w-]+\s+){0,4}?${DOC}\b`, 'i');
const QUESTION = /^\s*(?:what|which|why|how|when|where|who|whom|whose|is|are|was|were|does|do|did|has|have|should|shall|(?:can|could|may|would|will)\s+(?:i|we|it|this|they)|am\s+i|isn't|aren't|doesn't|don't)\b/i;
const ADVICE = /^\s*(?:please\s+)?(?:(?:can|could|would|will)\s+you\s+)?(?:tell\s+me|explain|describe|suggest|recommend|advise|list|identify|point\s+out|highlight|summari[sz]e|assess|evaluate|analy[sz]e|critique|comment\s+on|give\s+me\s+(?:feedback|suggestions|recommendations|a\s+list)|let\s+me\s+know)\b/i;
const SENTENCES = /(?<=[.?!])\s+|\n+/;

/** The message asks to change an RFP that already exists ("correct the attached RFP", "an improved version of my
 * RFP"). Questions and requests for advice about an RFP are not change requests. */
export const isRfpChangeRequest = (content: string): boolean => {
  const text = content.trim();
  if (!DOC_TERM.test(text)) return false;
  const changedTarget = CHANGED_TARGET.test(text) || TARGET_CHANGED.test(text);
  if (!EXISTING.test(text) && !changedTarget) return false;
  if (NEW_RFP.test(text) && !changedTarget && !VERSION_OF.test(text)) return false;
  return text.split(SENTENCES).some((sentence) => {
    if (!sentence.trim() || QUESTION.test(sentence)) return false;
    if (ADVICE.test(sentence)) return INSTRUCTION.test(sentence.slice(1));
    return INSTRUCTION.test(sentence) || CHANGED_TARGET.test(sentence) || TARGET_CHANGED.test(sentence);
  });
};

// Mirror of WANTS_NEW_RFP in backend/app/services/document_discovery.py: "I need a professional SAP BRIM Request for
// Proposal for ...", "We want an RFP for ...". "I need an explanation of an RFP" stays in normal chat.
const WANTS_NEW_RFP = /^(?:please\s+)?(?:(?:i|we)(?:['’](?:d\s+like|m\s+looking\s+for|re\s+looking\s+for)|(?:\s+(?:really|urgently|also|just))?\s+(?:need|want|require|would\s+like|(?:am|are)\s+looking\s+for))|(?:give|get|send)\s+me)\s+(?:to\s+(?:get|have|receive)\s+)?(?:a|an|one|new)\s+(?:(?!(?:of|about|on|regarding|for|to|with|in|from|explaining|explanation)\b)[\w-]+\s+){0,5}?(?:rfp|request\s+for\s+proposal|implementation\s+proposal)\b(?!\s+(?:templates?|checklists?|examples?|samples?|formats?|outlines?|guides?|guidelines|best\s+practices?|tips|definitions?|meanings?)\b)/i;

/** Client-side routing hint; the authenticated backend remains the authority for activation. */
export const isRfpCreationRequest = (content: string): boolean => {
  const text = content.trim();
  if (isRfpChangeRequest(text)) {
    return false;
  }
  if (WANTS_NEW_RFP.test(text)) {
    return true;
  }
  return /\b(create|draft|prepare|write|build|develop|generate)\b/i.test(text)
    && (
      /\b(rfp|request for proposal|implementation proposal)\b/i.test(text)
      || (/\bproposal\b/i.test(text) && /\bcustomer requirements(?: document)?\b/i.test(text))
    )
    && !/^\s*(what|how|why|when|who|where|should i|can you explain|explain|describe|tell me about|what is|how do i)\b/i.test(text);
};

// Mirror of backend/app/services/rfp_intent_classifier.py: messages the rules above cannot decide, and that talk
// about procurement, are classified by the API (POST /document-discovery/intent), which uses the LLM.
const INTENT_DOC = String.raw`(?:rfps?|rfqs?|rfis?|requests?\s+for\s+(?:proposals?|quotations?|information)|proposals?|tenders?)`;
const NOT_A_REQUEST_OPENER = /^\s*(?:please\s+)?(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?)?(?:what(?:['’]s)?|which|why|how|when|where|who|whom|whose|is|are|was|were|am|do|does|did|has|have|had|should|shall|may|might|must|isn['’]t|aren['’]t|doesn['’]t|don['’]t|explain|define|describe|tell\s+me\s+(?:about|what|how|why|whether|if)|show\s+me|compare|contrast|review|summari[sz]e|translate|evaluate|assess|analy[sz]e|critique|proofread|check|list|give\s+me\s+(?:feedback|an?\s+overview))\b/i;
const ARTIFACTS = String.raw`templates?|checklists?|examples?|samples?|formats?|outlines?|structures?|definitions?|meanings?|guides?|guidelines|best\s+practices?|tips|process(?:es)?|lifecycles?|glossary|terminology|comparisons?|basics`;
const ABOUT_RFPS = new RegExp(String.raw`\b${INTENT_DOC}\s+(?:${ARTIFACTS})\b|\b(?:${ARTIFACTS})\s+(?:of|for)\s+(?:an?\s+|the\s+)?(?:[\w-]+\s+){0,2}?${INTENT_DOC}\b`, 'i');
const EXISTING_DOC = new RegExp(String.raw`\b(?:attached|uploaded|enclosed|existing|current|this|these|that|those|previous|old|my|our|two|both)\b(?:\s+[\w-]+){0,2}?\s+${INTENT_DOC}\b`, 'i');
const PROCUREMENT = new RegExp(String.raw`\b(?:${INTENT_DOC}|tendering|procurement|procure|sourcing|bids?|bidding|bidders?|vendors?|suppliers?|(?:implementation|delivery|consulting|sap)\s+partners?|partners?|system\s+integrators?|integrators?|solicit\w*|statement\s+of\s+work)\b`, 'i');

/** The message is clearly not a request for a new RFP: a change, a question, an existing document, a template. */
export const isRefusedRfpIntent = (content: string): boolean => {
  const text = content.trim();
  return !text || isRfpChangeRequest(text) || NOT_A_REQUEST_OPENER.test(text) || ABOUT_RFPS.test(text) || EXISTING_DOC.test(text);
};

/** The rules neither open the questionnaire nor refuse, and the message talks about procurement: ask the API. */
export const needsRfpIntentCheck = (content: string): boolean =>
  !isRfpCreationRequest(content) && !isRefusedRfpIntent(content) && PROCUREMENT.test(content.trim());

/** A change to an attached RFP is applied by the chat API, which checks the attachment is a Word or PDF file. */
export const isRfpModificationRequest = (content: string): boolean => isRfpChangeRequest(content);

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
