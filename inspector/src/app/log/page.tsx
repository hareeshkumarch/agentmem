import { Suspense } from "react";

import { ChangeLog } from "@/components/change-log";
import { Loading } from "@/components/states";

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <ChangeLog />
    </Suspense>
  );
}
