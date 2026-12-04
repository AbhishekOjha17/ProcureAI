export const ACTION: Record<string, string> = {
  wait: "Wait", follow_up_polite: "Follow up politely", follow_up_firm: "Follow up firmly", escalate: "Escalate to a person",
  alt_quote_or_switch: "Get an alternative quote", expedite: "Pay to expedite", equivalent_search: "Search for an equivalent part",
};
export const act = (a?: string) => (a ? ACTION[a] || a : "—");
