"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { authClient } from "@/lib/auth/client";

type CurrentUserResponse = {
  display_name: string | null;
  email: string | null;
  workspaces: Array<{ id: string; name: string; role: string }>;
};

export function AtlasAccount() {
  const router = useRouter();
  const { data: session, isPending } = authClient.useSession();
  const [workspaceName, setWorkspaceName] = useState("Atlas Quant");
  const [apiMessage, setApiMessage] = useState("Connecting workspace…");
  const [signingOut, setSigningOut] = useState(false);
  const userId = session?.user?.id;

  useEffect(() => {
    let active = true;

    async function loadWorkspace() {
      if (!userId) return;

      try {
        const tokenResult = await authClient.token();
        const token = tokenResult.data?.token;
        if (!token) {
          throw new Error("The authenticated session did not return an API token.");
        }

        const response = await fetch("/api/v1/me", {
          headers: { Authorization: `Bearer ${token}` },
          cache: "no-store"
        });

        if (!response.ok) {
          if (response.status === 503) {
            const body = await response.json().catch(() => null);
            const dependency = body?.detail?.dependency;
            if (dependency === "account_allowlist") {
              throw new Error("Account approval is not configured yet.");
            }
            throw new Error("The Atlas API is not ready yet.");
          }
          if (response.status === 403) {
            throw new Error("This account is not approved for Atlas.");
          }
          throw new Error("Could not load the Atlas workspace.");
        }

        const profile = (await response.json()) as CurrentUserResponse;
        if (!active) return;
        setWorkspaceName(profile.workspaces[0]?.name ?? "Atlas Quant");
        setApiMessage("Workspace connected");
      } catch (cause) {
        if (!active) return;
        setApiMessage(cause instanceof Error ? cause.message : "Workspace connection failed.");
      }
    }

    if (!isPending && userId) {
      void loadWorkspace();
    }

    return () => {
      active = false;
    };
  }, [isPending, userId]);

  async function signOut() {
    setSigningOut(true);
    try {
      await authClient.signOut();
    } finally {
      router.replace("/auth/sign-in");
      router.refresh();
      setSigningOut(false);
    }
  }

  if (isPending) {
    return (
      <div className="sidebar-footer">
        <div className="avatar" aria-hidden="true">AQ</div>
        <div className="sidebar-user-copy">
          <div className="sidebar-user-name">Loading account…</div>
          <div className="sidebar-user-role">Checking session</div>
        </div>
      </div>
    );
  }

  if (!session?.user) {
    return (
      <div className="sidebar-footer">
        <div className="avatar" aria-hidden="true">AQ</div>
        <div className="sidebar-user-copy">
          <div className="sidebar-user-name">Atlas account</div>
          <div className="sidebar-user-role">Not signed in</div>
        </div>
      </div>
    );
  }

  const displayName = session.user.name?.trim() || session.user.email || "Atlas user";

  return (
    <div className="sidebar-footer sidebar-account">
      <div className="avatar" aria-hidden="true">
        {displayName.slice(0, 2).toUpperCase()}
      </div>
      <div className="sidebar-user-copy">
        <div className="sidebar-user-name" title={displayName}>{displayName}</div>
        <div className="sidebar-user-role" title={apiMessage}>
          {workspaceName} · {apiMessage}
        </div>
      </div>
      <button
        className="sidebar-signout"
        disabled={signingOut}
        onClick={() => void signOut()}
        type="button"
        aria-label="Sign out"
        title="Sign out"
      >
        {signingOut ? "…" : "Exit"}
      </button>
    </div>
  );
}
