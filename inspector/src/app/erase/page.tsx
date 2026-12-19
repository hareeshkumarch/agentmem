import { Suspense } from "react";

import { EraseConsole } from "@/components/erase-console";
import { Loading } from "@/components/states";

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <EraseConsole />
    </Suspense>
  );
}
