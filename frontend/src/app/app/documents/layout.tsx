import type { Metadata } from "next";
import type { ReactNode } from "react";

import { PRODUCT_NAME } from "@/lib/brand";

// Has a child route with its own title, so the template is passed down explicitly.
export const metadata: Metadata = { title: { default: "Documents", template: `%s · ${PRODUCT_NAME}` } };

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
