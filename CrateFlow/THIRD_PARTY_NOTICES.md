# Third-Party Notices

This project includes code or implementation ideas adapted from the
following MIT-licensed open-source projects:

- `bvandrc/serato-tools` (https://github.com/bvandrc/serato-tools)
  Copyright (c) 2025 bvandrc
- `zunnrecords1337/serato-key-buddy` (https://github.com/zunnrecords1337/serato-key-buddy)
  Copyright (c) 2026 zunn
- `SM4RTENHEIMER/keylight` (https://github.com/SM4RTENHEIMER/keylight)
  Copyright (c) 2026 SM4RTENHEIMER
- `shaunmac1/nextup` (https://github.com/shaunmac1/nextup)
  Copyright (c) 2026 Shaun McManus
- `backspinlabs/digcrate` (https://github.com/backspinlabs/digcrate)
  Copyright (c) 2025-2026 DigCrate contributors
- `CPJKU/beat_this` (https://github.com/CPJKU/beat_this)
  Copyright (c) Beat This! contributors
- `Zerouone01/serato-neural-prep` (https://github.com/Zerouone01/serato-neural-prep)
  Copyright (c) serato-neural-prep contributors
- `minzwon/sota-music-tagging-models` (https://github.com/minzwon/sota-music-tagging-models)
  Copyright (c) 2020 Music Technology Group, Universitat Pompeu Fabra
- `MTG/essentia` (https://github.com/MTG/essentia)
  Copyright (c) MTG, Universitat Pompeu Fabra
- Essentia Discogs-EffNet, MTG-Jamendo mood/theme and energy-related pretrained
  classification heads (https://essentia.upf.edu/models/)
  Copyright (c) MTG, Universitat Pompeu Fabra

## Icon Asset

The current application icon concept was generated with Canva at the user's
direction. The source image was then locally cropped, matted to a transparent
freeform silhouette, resized and packed as a macOS `.icns` asset.

## Bundled Runtime

Release builds bundle a Python runtime and the analysis environment required
by the application. The runtime and audio-model dependencies include
open-source packages such as Python (PSF License), NumPy (BSD-3-Clause),
SciPy (BSD-3-Clause), librosa (ISC), soundfile (BSD-3-Clause), soxr
(LGPL-2.1-or-later), Numba/LLVM (BSD-2-Clause), PyTorch and torchaudio
(BSD-style), Essentia and Essentia TensorFlow (AGPL-3.0-only), Beat This!
(MIT), and SOTA music tagging model files whose source and checksum are
recorded in the model cache. Package-level license files are preserved in
the bundled `site-packages` metadata.

The MTG pretrained model weights bundled under `models/essentia` are
licensed under **CC BY-NC-SA 4.0**:
https://creativecommons.org/licenses/by-nc-sa/4.0/

They are not licensed for unrestricted commercial use. Commercial distribution
requires a separate license from Universitat Pompeu Fabra (MTG):
https://www.upf.edu/web/mtg/contact

The Essentia library is licensed under **AGPL-3.0-only**. Source code and
license information:
https://github.com/MTG/essentia

The optional NetEase discovery feature is disabled by default and is governed
separately by the third-party service terms. CrateFlow does not bundle music
files, Serato libraries, personal state, backups, logs or user covers.

## MIT License

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
