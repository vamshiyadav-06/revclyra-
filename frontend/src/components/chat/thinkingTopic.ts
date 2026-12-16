const moduleTerms = {
  SOM: /\b(?:som|subscription[- ](?:orders?|management)|manag(?:e|ing) subscriptions?|provider (?:orders?|contracts?)|solution quotations?)\b/i,
  CC: /\b(?:cc|rating|charging|charge plans?|range tables?|pricing trees?|core tool)\b/i,
  CI: /\b(?:ci\d?|billing|invoic(?:e|es|ed|ing)|billable items?|consumption items?)\b/i,
  'FI-CA': /\b(?:fi[-\s]?ca|contract account(?:s|ing)?|payments?|open items?|dfkkop)\b/i,
};

export function thinkingTopic(prompt: string) {
  // These display labels use the user's question, excluding any attachment filenames.
  const question = prompt.replace(/^\[Attached:\s*.+?\]\n\n/, '');
  const modules = Object.entries(moduleTerms).filter(([, terms]) => terms.test(question));
  if (modules.length > 1 || /\b(?:end[- ]to[- ]end|cross[- ]module|order[- ]to[- ]cash|quote[- ]to[- ]cash|billing and revenue innovation management)\b/i.test(question)) {
    return 'BRIM';
  }
  if (modules.length === 1) return modules[0][0];
  if (/\bbrim\b/i.test(question)) return 'BRIM';
  if (/\b(?:sap|s\/4hana|abap|fiori|cds views?|pfcg)\b/i.test(question)) return 'SAP';
  return 'Processing';
}
