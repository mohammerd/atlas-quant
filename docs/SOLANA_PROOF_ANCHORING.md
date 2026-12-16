# Solana research proof anchoring

**Status:** Initial Anchor program and local tests are included. No program has been deployed, no wallet adapter exists, and no transaction has been submitted.

## Purpose

Atlas creates a private commitment to a research record and can later anchor only its opaque digest on Solana. Python creates and verifies the private proof bundle. The Anchor program stores the digest, submitting wallet and Solana clock timestamp in a deterministic program-derived address (PDA). The CLI does not contact an RPC endpoint or submit transactions.

## Commitment format

The proof bundle schema is `atlas.research-commitment.v1`. Its digest is:

~~~text
SHA-256(
  "atlas.research-commitment.v1\\x00"
  || 32-byte cryptographically random salt
  || UTF-8(canonical JSON payload)
)
~~~

Canonical JSON uses sorted keys, compact separators, UTF-8 encoding and rejects non-finite numbers and non-JSON values. The payload and salt remain inside the private bundle. Back up the bundle securely; losing the salt means the commitment cannot be reproduced. A salted digest is not encryption.

## Program

Instruction: `anchor_research_commitment([u8; 32])`. The PDA seeds are `"research_commitment" || commitment_digest`. The account stores the 32-byte digest, submitter public key, Solana clock Unix timestamp and PDA bump. Any signer can submit a non-zero digest and pays the transaction fee and account rent. Anchor's `init` constraint prevents the same digest PDA from being initialized twice.

The program has no instruction to edit, close or delete a record. It has no token, swap, custody, transfer, withdrawal, treasury or trading functionality. It does not verify original payload, methodology, data rights, performance claims or external review.

The deployed program's upgrade authority can replace its code while it remains upgradeable. Revoking that authority is irreversible and must not be done before independent review and an explicit decision.

## Local build and tests

Pinned versions: Anchor CLI 1.2.2, Solana CLI 4.1.2 and Rust 1.95.0. The Rust pin is required by the current Solana SBPF build dependencies.

~~~bash
cd onchain
anchor build --ignore-keys
SBF_OUT_DIR="$(pwd)/target/deploy" cargo test --features test-sbf
~~~

Cargo integration tests run from the program crate directory, so Mollusk needs an absolute `SBF_OUT_DIR` path. The build skips the program-keypair check because the declared program ID is a local-build placeholder. Before deployment, replace the placeholder with a dedicated program keypair and verify that the Rust source and `Anchor.toml` use the same ID.

Mollusk tests exercise account creation, digest/submitter/timestamp persistence, zero-digest rejection and deterministic PDA derivation. GitHub Actions runs the same build and tests for on-chain changes.

## Program ID and deployment

The declared program ID is a local-build placeholder; no private key is included. Before deployment, generate a dedicated program keypair, update the ID in the Rust source and `Anchor.toml`, and verify the generated IDL and build artefacts.

The first deployment target is Solana devnet. Use a dedicated test wallet and an explicitly configured RPC endpoint. Never commit wallet or program private keys, seed phrases, local keypair JSON files or RPC credentials.

Before mainnet, independently review account constraints, PDA seeds, errors, events and upgrade authority; rebuild from a clean checkout; verify the deployed executable against source; test receipt recovery and indexing; and add a read-only verifier for account owner, PDA, digest, submitter and timestamp.

## Product boundary

On-chain anchoring is optional. Research, backtesting, paper portfolios and the dashboard must work without a wallet or blockchain RPC. A successful write establishes only that a wallet submitted a particular digest to a particular program; it is not evidence that the research is correct, profitable, independently audited or suitable for trading.
