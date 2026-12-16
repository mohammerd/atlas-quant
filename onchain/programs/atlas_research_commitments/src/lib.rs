pub mod error;
pub mod state;

use anchor_lang::prelude::*;
use crate::{error::CommitmentError, state::ResearchCommitment};

declare_id!("5c1yD2bF5YyPmHuxMzqjoDYYufoami9Eek1XF3aBgvN1");

#[program]
pub mod atlas_research_commitments {
    use super::*;

    /// Store a research commitment digest in its deterministic PDA.
    /// The payload and private salt are never sent to this program.
    pub fn anchor_research_commitment(
        ctx: Context<AnchorResearchCommitment>,
        commitment: [u8; 32],
    ) -> Result<()> {
        require!(commitment != [0u8; 32], CommitmentError::ZeroCommitment);
        let record = &mut ctx.accounts.research_commitment;
        record.commitment = commitment;
        record.submitter = ctx.accounts.submitter.key();
        record.anchored_at = Clock::get()?.unix_timestamp;
        record.bump = ctx.bumps.research_commitment;
        emit!(ResearchCommitmentAnchored {
            commitment,
            submitter: record.submitter,
            anchored_at: record.anchored_at,
        });
        Ok(())
    }
}

#[derive(Accounts)]
#[instruction(commitment: [u8; 32])]
pub struct AnchorResearchCommitment<'info> {
    #[account(mut)]
    pub submitter: Signer<'info>,
    #[account(
        init,
        payer = submitter,
        space = 8 + ResearchCommitment::INIT_SPACE,
        seeds = [ResearchCommitment::SEED, commitment.as_ref()],
        bump
    )]
    pub research_commitment: Account<'info, ResearchCommitment>,
    pub system_program: Program<'info, System>,
}

#[event]
pub struct ResearchCommitmentAnchored {
    pub commitment: [u8; 32],
    pub submitter: Pubkey,
    pub anchored_at: i64,
}
