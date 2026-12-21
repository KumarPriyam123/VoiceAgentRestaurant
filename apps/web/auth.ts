import NextAuth from "next-auth";
import Google from "next-auth/providers/google";

import { loadEnv } from "@/env";
import { isAllowedGoogleProfile, resolveRole } from "@/staff/auth-config";

const env = loadEnv();

export const googleAuthConfigured = Boolean(
  env.GOOGLE_CLIENT_ID && env.GOOGLE_CLIENT_SECRET && env.AUTH_SECRET,
);

export const { handlers, auth, signIn, signOut } = NextAuth({
  secret: env.AUTH_SECRET,
  trustHost: env.AUTH_TRUST_HOST === "true",
  session: { strategy: "jwt" },
  pages: {
    signIn: "/staff/signin",
    error: "/staff/signin",
  },
  providers:
    env.GOOGLE_CLIENT_ID && env.GOOGLE_CLIENT_SECRET
      ? [
          Google({
            clientId: env.GOOGLE_CLIENT_ID,
            clientSecret: env.GOOGLE_CLIENT_SECRET,
          }),
        ]
      : [],
  callbacks: {
    signIn({ account, profile }) {
      if (account?.provider !== "google") return false;
      const runtimeEnv = loadEnv();
      return isAllowedGoogleProfile(
        {
          email: typeof profile?.email === "string" ? profile.email : null,
          email_verified:
            typeof profile?.email_verified === "boolean" ? profile.email_verified : null,
        },
        runtimeEnv,
      );
    },
    jwt({ token, user }) {
      const runtimeEnv = loadEnv();
      const email = typeof user?.email === "string" ? user.email : (token.email ?? null);
      token.email = email ? email.trim().toLowerCase() : null;
      token.role = resolveRole(token.email, runtimeEnv);
      return token;
    },
    session({ session, token }) {
      if (session.user) {
        if (typeof token.email === "string") {
          session.user.email = token.email;
        }
        session.user.role = token.role ?? null;
      }
      return session;
    },
  },
});
