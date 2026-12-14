# Third-party notices and licence audit

The toolkit is distributed under **GNU GPL version 3 (GPL-3.0)**; see LICENSE.
Copyright © 2026 hgknapper and contributors for original toolkit work.
Upstream components retain their original copyrights and licence terms below.
The decoder cites PKHeX PK6.cs/PokeCrypto.cs (kwsch and PKHeX contributors,
GPL-3.0); that source attribution is retained. The project's GPL distribution
does not replace the MIT/BSD notices for incorporated RNG reference work.

| Component/reference | Provenance | Terms/action |
|---|---|---|
| Egg6 model and species names | wwwwwwzx/3DSRNGTool | MIT; `licenses/3DSRNGTool-MIT.txt` retained |
| MT/TinyMT/SFMT reference implementations | Generator notices bundled with 3DSRNGTool | Original notices in `licenses/`; retained for Python adaptations |
| PK6 layout/decryption | kwsch/PKHeX, PK6.cs and PokeCrypto.cs | GPL-3.0; attribution retained, full GPL text in LICENSE |
| Ability names | Gen 6 factual identifier/name table | No ROM assets or artwork; factual labels retained |
| PokeReader/PCalc research | Public address/mechanics references | No complete source trees or binaries vendored |

Runtime dependencies are installed separately through pip or the OS. evdev is BSD, Capstone BSD, Pillow HPND, NumPy BSD, RapidOCR Apache-2.0 and ONNX Runtime MIT. Transitive packages retain their own licences. The ZIP contains no virtual environment or dependency wheel bundle.

No extracted Nintendo executable, CRO, ROM, save or RAM dump is distributed. Hash fingerprints identify bounded executable spans without reproducing those spans. Private research databases of unresolved redistribution status are excluded. Pokémon names/trademarks belong to their respective owners; this is an independent community toolkit.
