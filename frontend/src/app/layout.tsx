import type { Metadata } from "next";
import { Nav } from "@/components/nav";
import "./globals.css";

export const metadata: Metadata = {
  title: "Echo | Organizational Memory",
  description: "Remember why decisions were made.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>
        <Nav />
        <div className="app-main">{children}</div>
      </body>
    </html>
  );
}
