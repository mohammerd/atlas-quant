"use client";

import { useState, type FormEvent } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { authClient } from "@/lib/auth/client";

type AuthFormProps = {
  mode: "sign-in" | "sign-up";
};

export function AuthForm({ mode }: AuthFormProps) {
  const router = useRouter();
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const isSignUp = mode === "sign-up";

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError("");

    try {
      if (isSignUp) {
        const result = await authClient.signUp.email({
          name: name.trim(),
          email: email.trim().toLowerCase(),
          password
        });
        if (result.error) {
          throw new Error(result.error.message || "Account creation failed.");
        }
        router.push(`/auth/verify-email?email=${encodeURIComponent(email.trim().toLowerCase())}`);
        return;
      }

      const result = await authClient.signIn.email({
        email: email.trim().toLowerCase(),
        password
      });
      if (result.error) {
        throw new Error(result.error.message || "Sign-in failed.");
      }
      router.replace("/");
      router.refresh();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The request could not be completed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="auth-card">
      <div className="auth-card-heading">
        <span className="auth-eyebrow">ATLAS QUANT · PRIVATE WORKSPACE</span>
        <h1>{isSignUp ? "Create your account" : "Sign in to Atlas"}</h1>
        <p>
          {isSignUp
            ? "Create your account to access your research workspace. Email verification is required."
            : "Access your research, datasets and paper portfolio."}
        </p>
      </div>

      <form className="auth-form" onSubmit={submit}>
        {isSignUp ? (
          <label className="auth-field">
            <span>Full name</span>
            <input
              autoComplete="name"
              maxLength={120}
              required
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="Your name"
            />
          </label>
        ) : null}
        <label className="auth-field">
          <span>Email address</span>
          <input
            autoComplete="email"
            inputMode="email"
            type="email"
            required
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            placeholder="you@example.com"
          />
        </label>
        <label className="auth-field">
          <span>Password</span>
          <input
            autoComplete={isSignUp ? "new-password" : "current-password"}
            minLength={8}
            required
            type="password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            placeholder="At least 8 characters"
          />
        </label>

        {error ? <p className="auth-error" role="alert">{error}</p> : null}

        <button className="auth-submit" disabled={busy} type="submit">
          {busy ? "Please wait…" : isSignUp ? "Create account" : "Sign in"}
        </button>
      </form>

      <p className="auth-switch">
        {isSignUp ? "Already have an account?" : "New to Atlas?"}{" "}
        <Link href={isSignUp ? "/auth/sign-in" : "/auth/sign-up"}>
          {isSignUp ? "Sign in" : "Create an account"}
        </Link>
      </p>
      <p className="auth-footnote">
        Your account must use a verified email address. Workspace access is separately
        checked by Atlas.
      </p>
    </section>
  );
}
