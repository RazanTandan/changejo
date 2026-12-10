import type { Metadata } from "next";
import { Suspense } from "react";

import { ObservationPage } from "@/components/ChangeView";
import { Loading } from "@/components/ui";

export const metadata: Metadata = { title: "Saved version · Webpage Change Monitor" };

// The ID is only known at request time, so it is read inside <Suspense>
// (required with Cache Components); the data itself loads in the browser.
export default function Page({ params }: PageProps<"/observations/[id]">) {
  return (
    <main className="container">
      <Suspense fallback={<Loading label="Loading saved version…" />}>
        <ObservationPage params={params} />
      </Suspense>
    </main>
  );
}
