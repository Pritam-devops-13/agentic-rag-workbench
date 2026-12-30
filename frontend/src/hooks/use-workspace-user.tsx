"use client";

import { createContext, useContext, type ReactNode } from "react";

import type { User } from "@/lib/types";

const WorkspaceUserContext = createContext<User | null>(null);

export function WorkspaceUserProvider({ user, children }: { user: User; children: ReactNode }) {
  return <WorkspaceUserContext.Provider value={user}>{children}</WorkspaceUserContext.Provider>;
}

export function useWorkspaceUser(): User {
  const user = useContext(WorkspaceUserContext);
  if (!user) throw new Error("useWorkspaceUser must be used inside the authenticated workspace.");
  return user;
}
