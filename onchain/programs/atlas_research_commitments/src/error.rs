use anchor_lang::prelude::*;

#[error_code]
pub enum CommitmentError {
    #[msg("A zero-valued commitment digest cannot be anchored")]
    ZeroCommitment,
}
