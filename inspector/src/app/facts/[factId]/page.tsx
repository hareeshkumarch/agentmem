import { Suspense } from "react";

import { FactDetail } from "@/components/fact-detail";
import { Loading } from "@/components/states";

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <FactDetail />
    </Suspense>
  );
}
