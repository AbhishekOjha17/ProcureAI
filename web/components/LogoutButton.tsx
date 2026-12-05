"use client";
import { LogOut } from "lucide-react";
export default function LogoutButton() {
  return (<button title="Log out" aria-label="Log out" style={{ background: "none", border: 0, color: "#8b9098", cursor: "pointer", padding: 4 }}
    onClick={async () => { await fetch("/api/auth/logout", { method: "POST" }); window.location.href = "/login"; }}><LogOut size={15} /></button>);
}
