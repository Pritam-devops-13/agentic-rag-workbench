import type { Metadata } from "next";
import type { ReactNode } from "react";

import { AuthenticatedShell } from "@/components/layout/authenticated-shell";
import { PRODUCT_NAME } from "@/lib/brand";

// An object, not a plain string: a string here would drop the "%s · <product name>" template for every page below.
export const metadata: Metadata = { title: { default: "Overview", template: `%s · ${PRODUCT_NAME}` } };

export default function WorkspaceLayout({ children }: { children: ReactNode }) {
  return <AuthenticatedShell>{children}</AuthenticatedShell>;
}
