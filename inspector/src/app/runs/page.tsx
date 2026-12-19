import { Suspense } from "react";

import { RunsList } from "@/components/runs-list";
import { Loading } from "@/components/states";

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <RunsList />
    </Suspense>
  );
}
