"use client";

import { useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { authClient } from "@/lib/auth/client";

type VerifyEmailFormProps = {
  email: string;
};

export function VerifyEmailForm({ email }: VerifyEmailFormProps) {
  const router = useRouter();
  const [otp, setOtp] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError("");

    try {
      const result = await authClient.emailOtp.verifyEmail({
        email,
        otp: otp.trim()
      });
      if (result.error) {
        throw new Error(result.error.message || "The verification code was not accepted.");
      }

      await authClient.getSession();
      router.replace("/");
      router.refresh();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Email verification failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="auth-card">
      <div className="auth-card-heading">
        <span className="auth-eyebrow">EMAIL VERIFICATION</span>
        <h1>Check your inbox</h1>
        <p>
          Enter the verification code sent to <strong>{email}</strong>. The code is
          time-limited.
        </p>
      </div>

      <form className="auth-form" onSubmit={submit}>
        <label className="auth-field">
          <span>Verification code</span>
          <input
            autoComplete="one-time-code"
            autoFocus
            inputMode="numeric"
            maxLength={12}
            required
            value={otp}
            onChange={(event) => setOtp(event.target.value)}
            placeholder="Enter your code"
          />
        </label>
        {error ? <p className="auth-error" role="alert">{error}</p> : null}
        <button className="auth-submit" disabled={busy} type="submit">
          {busy ? "Verifying…" : "Verify email"}
        </button>
      </form>
      <p className="auth-switch">
        Wrong email address? <a href="/auth/sign-up">Create the account again</a>
      </p>
    </section>
  );
}
