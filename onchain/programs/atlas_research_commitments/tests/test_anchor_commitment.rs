#![cfg(feature = "test-sbf")]

use anchor_lang::{
    solana_program::{instruction::Instruction, program_error::ProgramError},
    AccountDeserialize, InstructionData, Space, ToAccountMetas,
};
use mollusk_svm::{program::keyed_account_for_system_program, result::Check, Mollusk};
use solana_account::Account as SolanaAccount;
use solana_pubkey::Pubkey;
use solana_sdk_ids::system_program;

use atlas_research_commitments::{accounts, instruction, state::ResearchCommitment};

fn build_instruction(submitter: Pubkey, commitment: [u8; 32]) -> (Instruction, Pubkey, u8) {
    let program_id = atlas_research_commitments::id();
    let (record, bump) = Pubkey::find_program_address(
        &[ResearchCommitment::SEED, commitment.as_ref()],
        &program_id,
    );
    let instruction = Instruction::new_with_bytes(
        program_id,
        &instruction::AnchorResearchCommitment { commitment }.data(),
        accounts::AnchorResearchCommitment {
            submitter,
            research_commitment: record,
            system_program: system_program::id(),
        }
        .to_account_metas(None),
    );
    (instruction, record, bump)
}

#[test]
fn stores_digest_submitter_timestamp_and_pda_bump() {
    let program_id = atlas_research_commitments::id();
    let mollusk = Mollusk::new(&program_id, "atlas_research_commitments");
    let submitter = Pubkey::new_unique();
    let commitment = [0x42; 32];
    let (instruction, record_address, expected_bump) = build_instruction(submitter, commitment);
    let accounts = vec![
        (submitter, SolanaAccount::new(1_000_000_000, 0, &system_program::id())),
        (record_address, SolanaAccount::default()),
        keyed_account_for_system_program(),
    ];
    let result =
        mollusk.process_and_validate_instruction(&instruction, &accounts, &[Check::success()]);
    let record_account = result.resulting_accounts.iter()
        .find(|(key, _)| *key == record_address)
        .map(|(_, account)| account)
        .expect("created research commitment PDA");
    assert_eq!(record_account.owner, program_id);
    assert_eq!(record_account.data.len(), 8 + ResearchCommitment::INIT_SPACE);
    let mut data: &[u8] = &record_account.data;
    let record = ResearchCommitment::try_deserialize(&mut data).expect("valid account data");
    assert_eq!(record.commitment, commitment);
    assert_eq!(record.submitter, submitter);
    assert!(record.anchored_at >= 0);
    assert_eq!(record.bump, expected_bump);
}

#[test]
fn rejects_zero_digest() {
    let program_id = atlas_research_commitments::id();
    let mollusk = Mollusk::new(&program_id, "atlas_research_commitments");
    let submitter = Pubkey::new_unique();
    let (instruction, record_address, _) = build_instruction(submitter, [0u8; 32]);
    let accounts = vec![
        (submitter, SolanaAccount::new(1_000_000_000, 0, &system_program::id())),
        (record_address, SolanaAccount::default()),
        keyed_account_for_system_program(),
    ];
    mollusk.process_and_validate_instruction(
        &instruction, &accounts, &[Check::err(ProgramError::Custom(6000))]
    );
}

#[test]
fn digest_maps_to_a_stable_unique_pda() {
    let program_id = atlas_research_commitments::id();
    let first = [0x11; 32];
    let second = [0x22; 32];
    let (first_a, _) = Pubkey::find_program_address(
        &[ResearchCommitment::SEED, first.as_ref()], &program_id
    );
    let (first_b, _) = Pubkey::find_program_address(
        &[ResearchCommitment::SEED, first.as_ref()], &program_id
    );
    let (second_address, _) = Pubkey::find_program_address(
        &[ResearchCommitment::SEED, second.as_ref()], &program_id
    );
    assert_eq!(first_a, first_b);
    assert_ne!(first_a, second_address);
}
