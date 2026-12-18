"""Pure reconciliation core for BillingDesk.

Nothing in this package imports Django or touches HTTP, the database or the
filesystem. The public demo, the workspace review screens and every export
use the same functions here, so the arithmetic has one code path.
"""
