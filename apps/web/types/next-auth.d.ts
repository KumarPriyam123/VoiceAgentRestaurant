import "next-auth";
import "next-auth/jwt";

import type { StaffRole } from "@/staff/auth-config";

declare module "next-auth" {
  interface Session {
    user: {
      email?: string | null;
      name?: string | null;
      image?: string | null;
      role?: StaffRole | null;
    };
  }
}

declare module "next-auth/jwt" {
  interface JWT {
    email?: string | null;
    role?: StaffRole | null;
  }
}
