import { Suspense } from "react";

import { JobsList } from "@/components/jobs-list";
import { Loading } from "@/components/states";

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <JobsList />
    </Suspense>
  );
}
