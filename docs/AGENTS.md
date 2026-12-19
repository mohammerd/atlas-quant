# Atlas agent architecture

## Purpose

Atlas agents are an orchestration layer over the existing Python research, compliance, risk and paper-simulation services. They do not replace domain logic and they do not receive direct database, filesystem, network, wallet or exchange credentials.

The initial foundation defines six specialised roles:

| Agent | Primary responsibility | Capabilities |
| --- | --- | --- |
| Scout | Approved market-data and dataset observations | Market-data and dataset reads |
| Quant | Strategy hypotheses and quantitative experiments | Dataset reads, research reads and bounded research jobs |
| Research | Supported experiments and research-result explanations | Dataset reads, research reads and bounded research jobs |
| Trader | Historical paper simulations | Required research, portfolio, risk and policy reads plus the paper-simulation tool |
| Portfolio | Saved paper balances, positions, exposure and simulation history | Research and paper-portfolio reads |
| Audit | Historical decision, risk, policy and audit evidence | Audit, portfolio, risk and policy reads |

## Execution model

1. An injected model provider returns a structured AgentPlan.
2. The runtime supplies only tool descriptions granted to the selected role.
3. Every requested tool must exist in the host-owned ToolRegistry.
4. The registry checks the role capability and declared side effect before invoking a host function.
5. Tool calls are bounded per request. The runtime does not execute shell commands, arbitrary Python, SQL, or unregistered network requests.
6. The result preserves the agent role, request ID, tool outputs and evidence references.

The provider interface is deliberately model-neutral. This foundation does not configure an LLM vendor or store provider credentials. A provider adapter can be added separately without changing the tool-permission policy.

## Paper trading scope

The Trader role is not read-only. It can receive the paper.simulation.run capability when the host explicitly registers it with register_paper_simulation_tool.

The host handler must resolve authorised dataset and paper-account identifiers, provide genuine instrument-policy evidence, create/select a fresh paper account and call the existing run_paper_strategy or run_multi_market_paper engine. These engines apply Atlas's independent Shariah policy and risk gates and create simulated orders/fills in the paper ledger.

The paper-simulation tool must never write ledger rows directly. A tool handler is not allowed to call a broker, private exchange API, wallet, signer, deposit, withdrawal or live order endpoint. No live-execution capability exists in the initial agent policy.

The current paper engines perform deterministic historical replay. They are not continuous intraday paper brokers, and a simulation result is not evidence of executable fills or future returns.

## Controls that remain outside agent authority

- Risk limits, cash accounting, paper fills and instrument eligibility remain in deterministic Python services.
- Agents cannot approve their own Shariah reviews or edit policy thresholds.
- Missing, stale, mismatched or unverified evidence must remain visible and fail closed where the existing domain gate requires it.
- Agent-generated claims are not evidence. Evidence references must point to stored datasets, runs, policy decisions or audit records.
- No agent has direct credentials, unrestricted network access or authority to grant another agent capabilities.
- No blockchain or wallet is required for agent execution or research persistence.

## Current implementation boundary

This change adds typed agent roles, capability manifests, an allowlisted tool registry, an injected provider protocol, a bounded runtime and the explicit paper-simulation adapter registration point. It does not yet connect a production LLM provider, authenticated dataset/research tools, a hosted job worker or the dashboard. Those integrations must be implemented only after the API's verified authentication and workspace-authorization boundary is complete.
