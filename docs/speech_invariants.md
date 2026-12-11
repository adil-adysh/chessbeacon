# Position inspection feedback

An inspection uses the position displayed when the command runs. The parser resolves the requested
scope and delivery options, chess logic supplies the facts, and presentation renders those facts.
Position inspection delivery is independent of the preference for pronouncing chess moves.

## Delivery

| Request | Required output |
| --- | --- |
| Broad, unfiltered query | Lead with a direct count or finding. Add context proportionate to the question. |
| Explicit collection | Identify every matching square, piece, move, or zone in default speech. |
| `brief` (Spatial Analysis) | Answer with the primary count or finding and enough qualification to identify its scope. |
| `full` or `details` | Open a native keyboard-readable report with the same facts and any additional detail. |

A default query must speak its answer even when the result is large. An explicit repeat must
speak again. A report opens once and returns focus to command input when dismissed. Invalid syntax
should point to a usable correction or help topic. An empty result should name the scope and say
that it has no matches. Unavailable facts should say why they could not be computed.

## Chess facts and wording

- Occupancy identifies pieces on squares. Control identifies geometric attacks. Access identifies
  legal moves. Defense, captures, obstructions, and safety judgments each describe a separate fact.
- Relationships identify their subject and object. Identify pieces by color, type, and square
  when several pieces could match. State which color and region a count covers.
- Use stable rank and file ordering. Compress only contiguous squares within a rank, with both
  endpoints spoken. Counts and compressed lists must describe the same set.
- Occupied and empty squares partition the requested region. White-exclusive, Black-exclusive,
  contested, and uncontrolled squares also partition it. Each side's total control includes the
  contested squares. Count legal move identities and distinct destination squares separately.
- Apply the same definitions to both colors and the same filters to all delivery modes. Preserve
  castling, promotion choices, and en passant when they are legal and match the query.

## Command contracts

| Command | Facts to preserve |
| --- | --- |
| `square` | Occupancy, controlling pieces, and matching legal access. |
| `control` | Broad control totals and their breakdown. Filtered square identities or exact controllers for a target square. |
| `access` | Legal moves and distinct destinations. Identify origins, destinations, and special move choices. |
| `region` | Occupancy, control, and access. For a small region such as the center, name its pieces, empty squares, controllers, and legal moves. |
| `space` | Comparable counts with their units, colors, and scope. |
| `zones` | Zone counts and sizes. For an explicit filter, include each zone's location and square membership. |
| `uncontrolled`, `files`, `file`, `rank`, `diagonal` | The requested square or file identities and their relevant classification. |
| `mobility`, `threats`, `value`, `compare` | Legal options or the concrete relationships and measurements behind the answer. |
| `pieces`, `weakpieces` | Each matching piece and the position facts that make it match. |
| `whatif` | Resolve a legal move at the inspected position and describe its consequences without changing the displayed game. |

Use in-app `help <command>` for syntax and practical examples. See
[Keyboard commands](keyboard_commands.md) for shortcuts and command availability.
