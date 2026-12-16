// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {AtlasResearchCommitments} from "../src/AtlasResearchCommitments.sol";

interface Vm {
    function warp(uint256 timestamp) external;
    function prank(address caller) external;
    function expectRevert(bytes4 revertData) external;
    function expectRevert(bytes calldata revertData) external;
}

contract AtlasResearchCommitmentsTest {
    Vm private constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));
    AtlasResearchCommitments private registry;

    function setUp() public {
        registry = new AtlasResearchCommitments();
    }

    function testAnchorsDigestWithSubmitterAndTimestamp() public {
        bytes32 digest = keccak256("atlas-test-commitment");
        address publisher = address(0xBEEF);
        uint256 expectedTimestamp = 1_800_000_000;

        vm.warp(expectedTimestamp);
        vm.prank(publisher);
        registry.anchor(digest);

        (address submitter, uint64 anchoredAt, bool exists) = registry.commitments(digest);
        require(submitter == publisher, "wrong submitter");
        require(anchoredAt == expectedTimestamp, "wrong timestamp");
        require(exists, "commitment missing");
    }

    function testRejectsZeroDigest() public {
        vm.expectRevert(AtlasResearchCommitments.ZeroCommitment.selector);
        registry.anchor(bytes32(0));
    }

    function testRejectsDuplicateDigest() public {
        bytes32 digest = keccak256("duplicate");
        registry.anchor(digest);

        vm.expectRevert(abi.encodeWithSelector(
            AtlasResearchCommitments.CommitmentAlreadyAnchored.selector,
            digest
        ));
        registry.anchor(digest);
    }

    function testDifferentDigestsCanBeAnchoredIndependently() public {
        bytes32 first = keccak256("first");
        bytes32 second = keccak256("second");

        registry.anchor(first);
        registry.anchor(second);

        (, , bool firstExists) = registry.commitments(first);
        (, , bool secondExists) = registry.commitments(second);
        require(firstExists && secondExists, "independent commitments missing");
    }
}
