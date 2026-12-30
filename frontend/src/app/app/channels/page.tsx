import { Suspense } from "react";

import ChannelsPage from "@/features/channels/channels-page";

// The page reads the address (the workspace and channel that are open), which needs a Suspense boundary above it.
export default function ChannelsRoute() {
  return <Suspense fallback={null}><ChannelsPage /></Suspense>;
}
