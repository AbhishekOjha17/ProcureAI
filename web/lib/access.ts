"use client";
// What the signed-in person may do, per skill: 0 off, 1 view, 2 run, 3 run + approve. Fetched once per page.
import { useEffect, useState } from "react";
import { api } from "./api";

let cache: Promise<any> | null = null;
export function useAccess() {
  const [a, setA] = useState<any>(null);
  useEffect(() => { (cache ||= api("me/access").catch(() => null)).then(setA); }, []);
  const level = (skill: string) => (a ? a.levels?.[skill] ?? 0 : 3);   // until loaded, don't grey anything out
  return { level, can: (skill: string, need = 2) => level(skill) >= need, role: a?.role, pricesHidden: !!a?.prices_hidden };
}
export const NEED_WORDS: Record<number, string> = { 1: "view", 2: "run", 3: "approve" };
