import Link from "next/link";
import { VerifyEmailForm } from "@/components/verify-email-form";

type VerifyEmailPageProps = {
  searchParams: Promise<{ email?: string }>;
};

export default async function VerifyEmailPage({ searchParams }: VerifyEmailPageProps) {
  const { email = "" } = await searchParams;
  const normalizedEmail = email.trim().toLowerCase();

  if (!normalizedEmail || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(normalizedEmail)) {
    return (
      <main className="auth-page">
        <section className="auth-card">
          <h1>Verification link is incomplete</h1>
          <p>Return to sign up and create your account again.</p>
          <Link className="auth-inline-link" href="/auth/sign-up">Back to sign up</Link>
        </section>
      </main>
    );
  }

  return (
    <main className="auth-page">
      <VerifyEmailForm email={normalizedEmail} />
    </main>
  );
}
