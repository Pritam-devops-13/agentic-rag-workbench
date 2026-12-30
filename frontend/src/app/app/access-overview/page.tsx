import { Suspense } from "react";

import AccessOverviewPage from "@/features/access/access-overview-page";

// The page reads the address (the view and its filters), which needs a Suspense boundary above it.
export default function AccessOverviewRoute() {
  return <Suspense fallback={null}><AccessOverviewPage /></Suspense>;
}
