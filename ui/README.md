# @undenia/ui

The Undenia design system, shared components and Community screens: overview, agents, sessions (what the agent says versus what the sensor saw), alerts, verification and sensor settings.

Used by the [community server](../community-server/) and by the hosted Undenia console, which adds its own screens on top. Paid features are not part of this package and never will be.

Stack: TypeScript, React.

## Languages

Every screen ships in English, French and Spanish. Translations live in ICU message catalogs in this package; a missing key fails CI.

## Publishing

- Published to npm as `@undenia/ui`, only from CI, with npm provenance.
- The npm organization requires 2FA for every member.
- No install scripts.

Status: not started. See the [roadmap](../ROADMAP.md).
