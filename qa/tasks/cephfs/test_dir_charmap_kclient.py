"""
Kernel client charmap checks.

Linux 7.1 through 7.4 advertise CephFS feature bit 22 for subvolume metrics.
The MDS uses that bit for CEPHFS_FEATURE_CHARMAP and clears it on any session
that sends kernel_version. These tests cover both consequences: name-creating
operations in a charmap directory are rejected, and the client cannot mount
when charmap is a required client feature.

https://tracker.ceph.com/issues/84955
"""

import logging

from teuthology.exceptions import CommandFailedError

from tasks.cephfs.cephfs_test_case import CephFSTestCase
from tasks.cephfs.kernel_mount import KernelMount

log = logging.getLogger(__name__)

# src/mds/cephfs_features.h CEPHFS_FEATURE_CHARMAP
CEPHFS_FEATURE_CHARMAP = 22


class TestCharMapKernel(CephFSTestCase):
    CLIENTS_REQUIRED = 1
    MDSS_REQUIRED = 1

    def setUp(self):
        super().setUp()
        if not isinstance(self.mount_a, KernelMount):
            self.skipTest("kernel client is required")

    def _kernel_sessions(self):
        sessions = self.fs.mds_asok(['session', 'ls'])
        found = []
        for session in sessions:
            metadata = session.get('client_metadata', {})
            if 'kernel_version' in metadata:
                found.append(session)
        return found

    def _assert_charmap_feature_cleared(self):
        sessions = self._kernel_sessions()
        self.assertTrue(sessions, "kernel mount has no session with kernel_version")
        mask = 1 << CEPHFS_FEATURE_CHARMAP
        for session in sessions:
            bits = session['client_metadata']['client_features']['feature_bits']
            self.assertEqual(
                int(bits, 16) & mask,
                0,
                f"client.{session['id']} kernel session still has charmap: {bits}")

    def _assert_eperm(self, cmd):
        try:
            proc = self.mount_a.run_shell_payload(cmd, wait=False)
            proc.wait()
        except CommandFailedError:
            self.assertIn("Operation not permitted", proc.stderr.getvalue())
        else:
            self.fail(f"should fail: {cmd}")

    def test_kernel_cannot_modify_charmap_dir(self):
        """
        That a kernel client cannot create, link, or rename into a charmap directory.
        """
        self.mount_a.run_shell_payload("mkdir ci && touch outside")
        self.mount_a.setfattr("ci", "ceph.dir.casesensitive", "0")
        self._assert_charmap_feature_cleared()

        for cmd in (
            "mkdir ci/READMEDIR",
            "touch ci/README",
            "ln -s . ci/symlink",
            "ln outside ci/hardlink",
            "mv outside ci/moved",
        ):
            self._assert_eperm(cmd)

        self.mount_a.run_shell_payload("ls ci && stat outside && touch outside2")

    def test_kernel_mount_rejected_when_charmap_required(self):
        """
        That a kernel client cannot mount when charmap is a required feature.
        """
        self.mount_a.umount_wait()
        self.fs.required_client_features("add", "charmap")
        try:
            with self.assert_cluster_log("lacks required features"):
                result = self.mount_a.mount(check_status=False)
            self.assertIsNotNone(result, "kernel mount succeeded with charmap required")
            exc, out, err = result
            blob = f"{exc}\n{out}\n{err}"
            log.info("rejected mount output:\n%s", blob)
            self.assertIn("Permission denied", blob)
        finally:
            if self.mount_a.is_mounted():
                self.mount_a.umount_wait()
            self.fs.required_client_features("rm", "charmap")
