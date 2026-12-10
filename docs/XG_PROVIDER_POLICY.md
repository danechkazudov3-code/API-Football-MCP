# xG/xGA provider policy

## Designated provider

StatZ is the designated source for xG/xGA when verified raw team-match observations are available. The project must not substitute PitchAPI, SStats.net, or another provider for xG/xGA without a separate user decision.

## Current availability

The publicly documented Statz Football connector exposes model projections, team/player statistics and fixture information. Its current documentation does not establish a supported raw team-match xG/xGA feed; Statz's competition-hub guide describes expected goals as coming soon. Therefore the production forecast currently uses actual-goals form and explicitly reports xG as unavailable. It does not silently substitute PitchAPI or treat Statz model projections as xG/xGA observations.

References:
- https://statz.ai/ai
- https://statz.ai/methodology/football
- https://statz.ai/about/how-to-use-statz-competition-hub

## Runtime behavior

- No unverified xG source is called by the forecast path.
- Missing StatZ xG/xGA is reported as `UNAVAILABLE`; the goals-based model remains available when its other inputs are sufficient.
- `VALUE_BET` remains disabled because the model has not passed independent validation.
- PitchAPI research scripts and historical artifacts are not used by the production recommendation path.
