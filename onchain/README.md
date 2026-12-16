# Atlas Solana programs

This is the Anchor workspace for optional research-proof anchoring. It is isolated from the Python research engine and FastAPI backend.

The workspace pins Anchor CLI 1.2.2, Solana CLI 4.1.2 and Rust 1.95.0. The Rust pin is required by the current Solana SBPF build dependencies.

~~~bash
anchor build --ignore-keys
SBF_OUT_DIR="$(pwd)/target/deploy" cargo test --features test-sbf
~~~

The absolute output path is important because Cargo runs integration tests from the program crate directory. Mollusk resolves `SBF_OUT_DIR` relative to that process's working directory.

The build skips the program-keypair check because the declared program ID is a placeholder for local builds. Do not deploy until a dedicated program keypair has been generated and the program ID updated consistently.

The program stores only a salted research commitment digest, submitter public key and timestamp. It has no token or trading functionality.

See [the Solana proof anchoring design](../docs/SOLANA_PROOF_ANCHORING.md) for data format, security boundaries and deployment gates.
