"""Live-agent path: turns a run_dispatch_cycle result into the real operational
plan (assignments.state TENTATIVE -> COMMITTED), notifies drivers, and handles
human overrides. See docs/superpowers/specs/2026-08-29-dispatcher-ui-design.md.

run_dispatch_cycle itself is unchanged and untouched by this package — it
already writes a TENTATIVE Assignment per covered load in every mode. This
package's job is entirely in what happens after: committing, notifying, and
superseding, none of which the solver needs to know about.
"""
