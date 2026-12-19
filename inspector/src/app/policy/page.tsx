import { Suspense } from "react";

import { PolicyEditor } from "@/components/policy-editor";
import { Loading } from "@/components/states";

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <PolicyEditor />
    </Suspense>
  );
}
