"""How the front end and the worker inside FreeCAD talk to each other.

The front end passes the job as JSON in the environment variable JOB_ENV and
the number of a pipe's write end in FD_ENV. The worker sends its messages
through that pipe, ending with a line STATUS_PREFIX + exit status.
"""

JOB_ENV = "PARAMETRIC_JOB"
FD_ENV = "PARAMETRIC_FD"
STATUS_PREFIX = "@@parametric-status@@ "
