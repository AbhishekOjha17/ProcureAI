"use client";
export default function LogoutButton() {
  return (<button className="btn ghost small" style={{ marginTop: 8, color: "#ccc", borderColor: "#333" }}
    onClick={async () => { await fetch("/api/auth/logout", { method: "POST" }); window.location.href = "/login"; }}>Log out</button>);
}
