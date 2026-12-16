// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @notice Append-only registry for opaque Atlas research commitment digests.
/// @dev Payloads and salts must remain off-chain. This contract stores no research data or funds.
contract AtlasResearchCommitments {
    struct Commitment {
        address submitter;
        uint64 anchoredAt;
        bool exists;
    }

    mapping(bytes32 => Commitment) public commitments;

    error ZeroCommitment();
    error CommitmentAlreadyAnchored(bytes32 commitmentHash);
    error TimestampOutOfRange();

    event ResearchCommitmentAnchored(
        bytes32 indexed commitmentHash,
        address indexed submitter,
        uint64 anchoredAt
    );

    /// @notice Publish an opaque 32-byte commitment. Anyone can call this function.
    /// @dev A successful transaction proves only that this address submitted this digest.
    function anchor(bytes32 commitmentHash) external {
        if (commitmentHash == bytes32(0)) {
            revert ZeroCommitment();
        }
        if (commitments[commitmentHash].exists) {
            revert CommitmentAlreadyAnchored(commitmentHash);
        }
        if (block.timestamp > type(uint64).max) {
            revert TimestampOutOfRange();
        }

        uint64 anchoredAt = uint64(block.timestamp);
        commitments[commitmentHash] = Commitment({
            submitter: msg.sender,
            anchoredAt: anchoredAt,
            exists: true
        });

        emit ResearchCommitmentAnchored(commitmentHash, msg.sender, anchoredAt);
    }
}
