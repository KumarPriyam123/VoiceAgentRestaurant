"use server";

import { signIn, signOut } from "../../auth";

export async function signInWithGoogle() {
  await signIn("google", { redirectTo: "/kitchen" });
}

export async function signOutStaff() {
  await signOut({ redirectTo: "/staff/signin" });
}
