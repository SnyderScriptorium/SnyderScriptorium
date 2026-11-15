"""Run the membership and audit-core test suites. Exit 0 = all scenarios passed."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_membership import main as membership_main
from test_audit_core import main as audit_main

if __name__ == "__main__":
    rc_membership = membership_main()
    rc_audit = audit_main()
    sys.exit(1 if (rc_membership or rc_audit) else 0)
