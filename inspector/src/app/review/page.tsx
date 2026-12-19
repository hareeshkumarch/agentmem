import { Suspense } from "react";

import { EntityReview } from "@/components/entity-review";
import { Loading } from "@/components/states";

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <EntityReview />
    </Suspense>
  );
}
