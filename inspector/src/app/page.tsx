import { Suspense } from "react";

import { Loading } from "@/components/states";
import { MemoryExplorer } from "@/components/memory-explorer";

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <MemoryExplorer />
    </Suspense>
  );
}
