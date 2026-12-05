"use client";
// Wraps a button: if the role's level on the skill is too low, the button is greyed out and the tooltip says why.
import { cloneElement, type ReactElement } from "react";
import { NEED_WORDS, useAccess } from "@/lib/access";

export default function Gate({ skill, need = 2, children }: { skill: string; need?: number; children: ReactElement<any> }) {
  const { can, role } = useAccess();
  if (can(skill, need)) return children;
  return (<span title={`${role || "Your role"} can't ${NEED_WORDS[need]} ${skill}`} style={{ cursor: "not-allowed", display: "inline-flex" }}>
    {cloneElement(children, { disabled: true, onClick: undefined, style: { ...(children.props.style || {}), opacity: 0.4, pointerEvents: "none" } })}
  </span>);
}
