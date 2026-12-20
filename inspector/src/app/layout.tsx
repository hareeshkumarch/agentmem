import type { Metadata } from "next";
import { Suspense, type ReactNode } from "react";

import { Nav } from "@/components/nav";
import { Providers } from "@/components/providers";
import { Loading } from "@/components/states";

import "./globals.css";

export const metadata: Metadata = {
  title: "agentmem inspector",
  description: "See what an agent knew, when it learned it and why it changed.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body className="min-h-screen antialiased">
        <Suspense fallback={<Loading />}>
          <Providers>
            <Nav />
            <main>{children}</main>
          </Providers>
        </Suspense>
      </body>
    </html>
  );
}
