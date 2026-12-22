import { Suspense } from "react";

import { AskMemory } from "@/components/ask-memory";
import { Loading } from "@/components/states";

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <AskMemory />
    </Suspense>
  );
}
