---
name: bird-census
description: Record bird sightings and correct species counts on the bird census server. Use when asked to log birds that were seen, or to reset a species' count.
---

# Bird census

1. **Log a sighting** with `record_sighting(name, amount)`. One call per species. Use the species name
   as the user wrote it, singular and capitalized ("Robin", not "robins").
   Sightings over 100 birds ask the user to confirm first. If they decline, say so and stop; don't retry.
2. **Reset a count** with `reset_species_count(name)`. It always asks the user first, and matches every
   species whose name contains `name`, so pass the full species name.
3. Report each result in one line: `Species: new count`.
