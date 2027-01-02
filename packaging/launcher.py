import sys

from circuitforge.core import prepared

if (done := prepared.run(sys.argv)) is not None:
    raise SystemExit(done)  # without a window, and without loading what one needs

from circuitforge.app import main

raise SystemExit(main())
