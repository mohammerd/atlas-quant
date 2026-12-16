use anchor_lang::prelude::*;

#[account]
#[derive(InitSpace)]
pub struct ResearchCommitment {
    pub commitment: [u8; 32],
    pub submitter: Pubkey,
    pub anchored_at: i64,
    pub bump: u8,
}

impl ResearchCommitment {
    pub const SEED: &'static [u8] = b"research_commitment";
}
