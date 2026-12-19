import { Suspense } from "react";

import { RunViewer } from "@/components/run-viewer";
import { Loading } from "@/components/states";

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <RunViewer />
    </Suspense>
  );
}
