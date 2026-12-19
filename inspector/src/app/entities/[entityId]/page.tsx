import { Suspense } from "react";

import { EntityTimeline } from "@/components/entity-timeline";
import { Loading } from "@/components/states";

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <EntityTimeline />
    </Suspense>
  );
}
