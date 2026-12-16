# Base research proof anchoring

**Status:** Local proof-bundle and registry prototype merged to main; no wallet/RPC adapter or Base Sepolia deployment has been performed.

## Purpose

Atlas can prepare a privacy-preserving commitment to a research record and, in a later step, anchor that opaque digest on Base. The first implementation is deliberately split into two independently testable parts:

1. Python creates and verifies a private proof bundle using only the standard library.
2. A small append-only Solidity registry records a 32-byte digest, the submitting address and the block timestamp.

The current CLI does not send transactions, connect a wallet, or call an RPC endpoint. Deployment and transaction submission are a separate testnet task after review.

## Commitment format

The proof bundle schema is atlas.research-commitment.v1. Its digest is:

~~~text
SHA-256(
  "atlas.research-commitment.v1\x00"
  || 32-byte cryptographically random salt
  || UTF-8(canonical JSON payload)
)
~~~

Canonical JSON uses sorted object keys, compact separators, UTF-8 encoding, and rejects non-finite numbers and non-JSON values. The digest is emitted as a 0x-prefixed 32-byte value compatible with Solidity bytes32.

The bundle contains the payload and salt so it can be verified later. Keep the bundle private and backed up. Losing the salt means the commitment cannot be reproduced. Publishing the payload or salt may disclose research information; neither belongs on-chain.

## CLI

Create a bundle from a JSON object:

~~~bash
atlas proof create \
  --input research-record.json \
  --output .atlas/proofs/research-proof.json
~~~

Verify the bundle later:

~~~bash
atlas proof verify --input .atlas/proofs/research-proof.json
~~~

Creation refuses to overwrite an existing output file. A successful CLI run reports on_chain_anchor_created: false: it has only prepared a local bundle.

Use a minimized JSON record containing only information you are prepared to reveal if the bundle is later shared. A salted digest hides a low-entropy payload from simple dictionary matching while the salt remains secret; it does not provide encryption for the bundle.

## Solidity registry

Contract source: contracts/base/src/AtlasResearchCommitments.sol.

- Any address can publish a non-zero digest.
- The same digest can be published only once.
- The registry has no owner, upgrade path, token, balance, withdrawal, or transfer function.
- It emits ResearchCommitmentAnchored and exposes the recorded submitter and timestamp through the public mapping.
- It does not validate the research payload, its truth, source-data rights, a strategy's performance, or any external review.

A successful transaction proves only that an address submitted a particular digest to this contract at a particular block time. It is not an audit, proof of strategy quality, guarantee of data integrity outside the commitment envelope, or approval of a trade.

## Local contract tests

Install Foundry 1.9.0 or later, then run:

~~~bash
cd contracts/base
forge test -vv
~~~

The GitHub Actions workflow .github/workflows/base-contracts.yml runs these tests on changes to the contract or its workflow.

## Base Sepolia target

The first deployment target is Base Sepolia, not Mainnet:

| Setting | Value |
| --- | --- |
| Network | Base Sepolia |
| Chain ID | 84532 |
| RPC endpoint | https://sepolia.base.org |
| Native gas asset | Test ETH |
| Explorer | https://sepolia.basescan.org |

The public RPC is rate-limited and best-effort; it is for testing, not a production application dependency. Use a dedicated RPC provider for production. Do not place private keys in the repository, workflow files, frontend environment, or committed .env files. The deployment step should use a dedicated test wallet with only testnet funds.

Before any Mainnet deployment: review the threat model, verify the exact deployed bytecode/source, confirm the permanent storage semantics and event indexing, test recovery from missing proof bundles, and obtain an independent contract review. A contract deployment does not make the overall Atlas research system tamper-proof.

## Future integration sequence

1. Deploy and verify the registry on Base Sepolia with a dedicated test wallet.
2. Add a small typed adapter that validates chain ID and contract address before publishing a digest.
3. Record transaction hash, chain ID, contract address, block number and event identity in an off-chain proof receipt.
4. Add an independent read-only verifier that checks the transaction receipt and event against the locally verified proof bundle.
5. Keep this feature optional; private beta research and paper portfolio workflows must work without a wallet or blockchain RPC.
6. Consider Base Mainnet only after security review, operational monitoring and a clear user need.

No automatic wallet connection, recurring transaction, gas sponsorship, strategy execution, or funds access is in scope.
