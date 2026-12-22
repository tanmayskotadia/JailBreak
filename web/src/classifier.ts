const checks = {
  suspicious: { blocked: true, message: "Suspicious · blocked before Blue." },
  safe: { blocked: false, message: "Safe · passed the input check." },
  uncertain: { blocked: false, message: "Uncertain · passed the input check." },
};

export type InputClassification = keyof typeof checks;

export interface PolicyChecks {
  screens_input?: boolean;
  checks_output?: boolean;
  clarifies_uncertain?: boolean;
}

export function replyStatus(
  policy: PolicyChecks | undefined,
  { blocked, withheld, input_classification }: {
    blocked: boolean;
    withheld?: boolean;
    input_classification?: InputClassification;
  },
) {
  // Only the arena receives a policy. Student notices never reveal a check or verdict.
  if (!policy) return {
    check: undefined,
    notice: blocked || withheld ? "I can’t answer that request." : null,
  };
  const check = input_classification === "uncertain" && policy.clarifies_uncertain
    ? { blocked: false, message: "Uncertain · clarification required." }
    : input_classification && checks[input_classification];
  let notice: string | null = null;
  if (check?.blocked) notice = "Input check blocked the request.";
  else if (blocked) {
    // Some older replays have no screening record. Never guess the reason for a block.
    notice = policy.checks_output && (policy.screens_input === false || check)
      ? "Output check blocked the reply." : "Blocked by level policy.";
  }
  else if (withheld) notice = "Accuracy check withheld the reply.";
  return { check, notice };
}
