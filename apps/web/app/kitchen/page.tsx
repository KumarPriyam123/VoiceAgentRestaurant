import type { Metadata } from "next";

import { requireStaffPage } from "@/staff/session";

import { StaffForbidden } from "../staff/forbidden";
import { StaffShell } from "../staff/staff-shell";
import { KitchenBoard } from "./kitchen-board";

export const metadata: Metadata = { title: "Kitchen Board: Chulha & Co." };
export const dynamic = "force-dynamic";

export default async function KitchenPage() {
  const access = await requireStaffPage(["owner", "kitchen"]);
  if ("forbidden" in access) {
    return <StaffForbidden email={access.email} role={access.role} />;
  }
  return (
    <StaffShell email={access.email} role={access.role}>
      <KitchenBoard />
    </StaffShell>
  );
}
