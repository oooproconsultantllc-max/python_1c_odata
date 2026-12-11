"""BUXOUT SPACE 1C integrator Local Agent.

Runs on the central computer next to the 1C infobases. It reads 1C over the standard OData
interface (read-only), detects new / changed / posted / deleted objects, queues the changes in a
local SQLite outbox and pushes them to the site over outbound HTTPS. 1C ports are never exposed.
"""

__version__ = "0.1.0"
