import type { Metadata } from "next";

import { requireStaffPage } from "@/staff/session";

import { StaffForbidden } from "../staff/forbidden";
import { StaffShell } from "../staff/staff-shell";
import { OwnerDashboard } from "./owner-dashboard";

export const metadata: Metadata = { title: "Owner Dashboard: Chulha & Co." };
export const dynamic = "force-dynamic";

export default async function OwnerPage() {
  const access = await requireStaffPage(["owner"]);
  if ("forbidden" in access) {
    return <StaffForbidden email={access.email} role={access.role} />;
  }
  return (
    <StaffShell email={access.email} role={access.role}>
      <OwnerDashboard />
    </StaffShell>
  );
}
