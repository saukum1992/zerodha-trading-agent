"""
Verification test running last in the discovery order (alphabetically sorted).
Asserts that the real data/ directory remained completely untouched,
with identical file paths, file sizes, modification times, and SHA-256 digests.
"""

import unittest

from tests._isolation import INITIAL_DATA_SNAPSHOT, take_data_snapshot


class TestZZDataUnchanged(unittest.TestCase):
    def test_data_directory_completely_unchanged(self):
        """Asserts that no file in the real data/ directory was added, deleted, or modified."""
        final_snapshot = take_data_snapshot()

        initial_files = set(INITIAL_DATA_SNAPSHOT.keys())
        final_files = set(final_snapshot.keys())

        # Check for newly created files
        created_files = final_files - initial_files
        self.assertEqual(
            created_files,
            set(),
            f"Test suite leaked new file(s) into real data/: {created_files}",
        )

        # Check for deleted files
        deleted_files = initial_files - final_files
        self.assertEqual(
            deleted_files,
            set(),
            f"Test suite deleted file(s) from real data/: {deleted_files}",
        )

        # Check that existing files have identical sizes, mtimes, and digests
        modified_files: list[str] = []
        for rel_path, (init_size, init_mtime, init_hash) in INITIAL_DATA_SNAPSHOT.items():
            curr_size, curr_mtime, curr_hash = final_snapshot[rel_path]
            diffs: list[str] = []
            if init_size != curr_size:
                diffs.append(f"size changed from {init_size} to {curr_size}")
            if init_mtime != curr_mtime:
                diffs.append(f"mtime changed from {init_mtime} to {curr_mtime}")
            if init_hash != curr_hash:
                diffs.append(f"hash changed from {init_hash[:8]} to {curr_hash[:8]}")
            if diffs:
                modified_files.append(f"{rel_path}: {', '.join(diffs)}")

        self.assertEqual(
            modified_files,
            [],
            "Test suite modified file(s) in real data/:\n" + "\n".join(modified_files),
        )


if __name__ == "__main__":
    unittest.main()
