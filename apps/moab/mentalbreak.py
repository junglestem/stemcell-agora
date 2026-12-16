"""Mental Break (#333): the games drawer on the right side of the board.

One registry: what the shelf draws (a cartridge per game), what the CRT monitor loads, and what the credits section says. Every game is a folder of self-hosted
static files under `static/shell/mentalbreak/games/<folder>/`, with its own LICENSE; nothing is fetched from anywhere else, and nothing is kept on the server
(a text adventure's saves and an arcade game's best score live in the browser's localStorage; the one exception is Chess's Vs Player, #370, whose networked games live on the server, see docs/mental-break.md). A game with no verifiable permissive license is not on this list:
see docs/mental-break.md for the ones that were considered and left out.
"""
from dataclasses import dataclass

TRADEMARK_NOTE = (
    "Zork is a trademark of its owner, and this board is not affiliated with Microsoft or Activision. The MIT license covers the code, not the trademark. "
    "Pac-Man, Space Invaders, Asteroids and Frogger are the names of classic games and belong to their owners; these are independent open-source re-creations "
    "and this board is not affiliated with those owners either. Brick Wall, Sky Hop, Road Hopper, Protector, Tetrix, Centibug and Missile Defense are independent open-source re-creations of classic arcade genres, each under a name of its own. Sea Battle is an independent open-source re-creation of a classic naval guessing game, under a name of its own. Sudoku is a generic name for a number-placement puzzle; this board is not affiliated with any publisher of the puzzle. Mine Field is an independent open-source re-creation of a classic puzzle genre, under a name of its own. Ludo is a generic name for the cross-and-circle race game; this board is not affiliated with any publisher of it. Solitaire is the name of a family of public-domain card games. Global Thermonuclear War is a scripted joke that nods to a 1983 film; it is not affiliated with that film's owners."
)

STATIC_ROOT = "shell/mentalbreak/games/"


@dataclass(frozen=True)
class Game:
    key: str  # the cartridge's data-key
    title: str  # the full title, for the monitor's plate and the credits
    cart: tuple  # the title as the cartridge's label letters it, one string per line (all caps)
    kind: str  # the shelf row it stands in: "adventure", "arcade", "puzzle" or "board" (ROWS)
    page: str  # the game's page under STATIC_ROOT
    query: str  # appended to the page's URL: one Zork page plays all three stories
    art: str  # the label scene's template (templates/shell/mb_art/<art>.html): original flat-vector art drawn for this build
    accent: str  # the label's colour bands, in the Atari / C64 cartridge spirit
    ink: str  # the title's colour on the dark band
    controls: str  # one line on the monitor's plate
    scored: bool  # an arcade game reports a score; the shelf keeps the best, in the browser
    source: str  # where the vendored code is from (text, not a link: the board makes no outbound calls)
    license: str  # the license's name
    holder: str  # the copyright line the license carries
    note: str  # what was changed or left out, honestly

    @property
    def asset_path(self) -> str:
        return "games/" + self.page

    @property
    def art_template(self) -> str:
        return f"shell/mb_art/{self.art}.html"

    @property
    def cart_lines(self) -> list[dict]:
        """The label's lettering, placed in the cartridge's title band (a 19-unit band, 64 wide): sized so the longest line fits (a heavy capital is about 0.66 em wide)."""
        size = round(min(13.0, 62 / (0.66 * max(len(line) for line in self.cart))), 1)
        if len(self.cart) == 1:
            return [{"text": self.cart[0], "y": round(72.5 + size * 0.36, 1), "size": size}]
        size = min(size, 8.6)
        return [{"text": text, "y": 69 + 8.4 * i, "size": size} for i, text in enumerate(self.cart)]


GAMES = (
    Game("zork1", "Zork I: The Great Underground Empire", ("ZORK I",), "adventure", "zork/index.html", "?story=zork1", "zork", "#0b6b3a", "#fdf3d6",
         "Type a command, press Enter. Try: open mailbox", False,
         "historicalsource/zork1 (compiled story file), played with Parchment", "MIT", "Copyright (c) 2025 Microsoft",
         "The compiled story file, unmodified, played by the Parchment interpreter (MIT)."),
    Game("zork2", "Zork II: The Wizard of Frobozz", ("ZORK II",), "adventure", "zork/index.html", "?story=zork2", "zork", "#1d5fa8", "#fdf3d6",
         "Type a command, press Enter.", False,
         "historicalsource/zork2 (compiled story file), played with Parchment", "MIT", "Copyright (c) 2025 Microsoft",
         "The compiled story file, unmodified, played by the Parchment interpreter (MIT)."),
    Game("zork3", "Zork III: The Dungeon Master", ("ZORK III",), "adventure", "zork/index.html", "?story=zork3", "zork", "#6b3fa0", "#fdf3d6",
         "Type a command, press Enter.", False,
         "historicalsource/zork3 (compiled story file), played with Parchment", "MIT", "Copyright (c) 2025 Microsoft",
         "The compiled story file, unmodified, played by the Parchment interpreter (MIT)."),
    Game("asteroids", "Asteroids", ("ASTEROIDS",), "arcade", "asteroids/index.html", "", "asteroids", "#0e7c8c", "#fdf3d6",
         "Left / Right turn, Up thrusts, Space fires, P pauses.", True,
         "dmcinnes/HTML5-Asteroids", "MIT", "Copyright (c) 2010 Doug McInnes",
         "Its two sound clips and its typeface carried no license we can verify, so they are not shipped: the sounds are replaced by ones generated for this repository, and the text is drawn in a small stroke font made here."),
    Game("spaceinvaders", "Space Invaders", ("SPACE", "INVADERS"), "arcade", "spaceinvaders/index.html", "", "spaceinvaders", "#c4561a", "#fdf3d6",
         "Left / Right move, Space fires, P pauses.", True,
         "dwmkerr/spaceinvaders", "MIT", "Copyright (c) 2019 Dave Kerr",
         "Its sound clips (taken from a fan site's rips of the arcade original) and its page's analytics and CSS reset are not shipped; the sounds are replaced by ones generated for this repository. The upstream draws every invader, the ship and the shields as plain rectangles; the invader bitmaps, the domed cannon, the mystery saucer, the bunkers and their tones are drawn and written for this repository."),
    Game("pacman", "Pac-Man", ("PAC-MAN",), "arcade", "pacman/index.html", "", "pacman", "#d9a60a", "#231a00",
         "Arrows steer. N new game, P pause, S sound.", True,
         "daleharvey/pacman", "WTFPL", "Copyright (C) 2004 Sam Hocevar (the license text); code by Dale Harvey",
         "Its audio (samples of the arcade original) and its webfont carried no license we can verify, so they are not shipped: the sounds are replaced by ones generated for this repository, and the text uses the system's monospace face."),
    Game("frogger", "Frogger", ("FROGGER",), "arcade", "frogger/index.html", "", "frogger", "#4f9a1c", "#fdf3d6",
         "Arrows hop. Space or P pauses, C changes the palette.", True,
         "wstackable/frogger", "CC0 1.0", "Public domain dedication (CC0 1.0 Universal)",
         "Its music/ folder is not shipped (the upstream notes record that three of its tracks have an unresolved license), so there is no radio; every sound effect is synthesised in the game."),
    Game("snake", "Snake", ("SNAKE",), "arcade", "snake/index.html", "", "snake", "#c2377a", "#fdf3d6",
         "Arrows steer. P pauses. Space plays again.", True,
         "he-is-talha/html-css-javascript-games (24-Snake-Game)", "MIT", "Copyright (c) 2024 Talha Bin Yousaf",
         "Its alert() on game over is an in-page message with a replay key, its Google font, remote favicon and Font Awesome on-screen arrows are not shipped (system fonts, arrow keys only), its high-score storage key is namespaced to this board, a quick double turn can no longer fold the snake back onto itself, and the food never lands on the snake."),
    Game("brickwall", "Brick Wall", ("BRICK", "WALL"), "arcade", "brickwall/index.html", "", "brickwall", "#c2307a", "#fdf3d6",
         "Left / Right or the mouse move the paddle.", True,
         "he-is-talha/html-css-javascript-games (18-Breakout-Game)", "MIT", "Copyright (c) 2024 Talha Bin Yousaf",
         "Its page chrome, rules panel, Google Fonts import and remote favicon are not shipped; the mouse steers the paddle, the bricks are coloured in bands, the wall refills when it is cleared (upstream's refill rule never fired), and the game is silent."),
    Game("skyhop", "Sky Hop", ("SKY HOP",), "arcade", "skyhop/index.html", "", "skyhop", "#2f8fd8", "#fdf3d6",
         "Left / Right (or A / D) steer. Space plays, P pauses.", True,
         "he-is-talha/html-css-javascript-games (04-Doodle-Jump-Game)", "MIT", "Copyright (c) 2024 Talha Bin Yousaf",
         "Its Google fonts, remote favicon, promo comments and on-screen arrow buttons are not shipped (system fonts, keyboard only); its best-score storage key is namespaced to this board; Space or Enter starts and replays, P pauses, the physics run on a fixed 60 Hz step so a fast screen does not speed the game up, and the game is silent."),
    Game("roadhopper", "Road Hopper", ("ROAD", "HOPPER"), "arcade", "roadhopper/index.html", "", "roadhopper", "#3f8f2e", "#fdf3d6",
         "Arrows hop. Space plays again.", True,
         "he-is-talha/html-css-javascript-games (07-Crossy-Road-Game), on Three.js r99", "MIT", "Copyright (c) 2024 Talha Bin Yousaf",
         "Its Google font, remote favicon, CDN copy of Three.js and on-screen arrow buttons are not shipped (system fonts, arrow keys, the shared self-hosted Three.js, credited separately); the screen follows the monitor's size, the chicken stays where it was hit until Space or Enter (or the Retry button) hops again, and the score goes to the monitor. The game is silent."),
    Game("centibug", "Centibug", ("CENTIBUG",), "arcade", "centibug/index.html", "", "centibug", "#2f8a32", "#fdf3d6",
         "Arrows or WASD move. Space or click shoots. P pauses.", True,
         "KilledByAPixel/LittleJSArcade (centibug.html), LittleJS 1.31.0", "MIT", "Copyright (c) 2026 Frank Force",
         "The release engine and the arcade templates (gameFx, textureGenerator, menus) are inlined into the one page. The build-switch loader is not shipped. Save keys are prefixed moab-mb-centibug- (the upstream save name was the classic's). The engine's Newgrounds gateway call is removed. P pauses, because Escape is the monitor's; the upstream's P key downloaded an atlas image and is not shipped. The canvas is 16:9 and letterboxed on the monitor. Sound is the engine's WebAudio, gated by the bridge."),
    Game("missiledefense", "Missile Defense", ("MISSILE", "DEFENSE"), "arcade", "missiledefense/index.html", "", "missiledefense", "#c24a12", "#fdf3d6",
         "Click where a burst should land.", True,
         "KilledByAPixel/LittleJSArcade (games/missileDefense.html)", "MIT", "Copyright (c) 2026 Frank Force",
         "The LittleJS engine (MIT, Copyright 2021 Frank Force) and the arcade templates are inlined into the one page. Save keys are namespaced to this board, the Newgrounds gateway is not called, and the arcade launcher does not message the parent. A 16:9 field is letterboxed on the monitor. The final score is reported to the shelf, except a run that used the T assist, which reports nothing even if the assist is turned off before the end."),
    Game("wopr", "Global Thermonuclear War", ("THERMONUCLEAR", "WAR"), "arcade", "wopr/index.html", "", "wopr", "#b3261e", "#fdf3d6",
         "Type anything and press Enter. It plays itself out.", False,
         "Written for this board: a scripted terminal gag, not a game", "Original (no third-party code)", "Written for this repository",
         "An easter egg: a fixed sequence that ends on its own. It contains no third-party code, fonts, images or sounds."),
    Game("jouster", "Jouster", ("JOUSTER",), "arcade", "jouster/index.html", "", "jouster", "#9c4024", "#fdf3d6",
         "Left / Right or A / D steer. Space, Up, W or click flaps.", True,
         "KilledByAPixel/LittleJSArcade (Jouster), with LittleJS", "MIT", "Copyright (c) 2026 and 2021 Frank Force",
         "The 10-wave game uses a 4:3 canvas, the CRT sound controls and the Mental Break leaderboard. Art and sound in the game are generated locally."),
    Game("protector", "Protector", ("PROTECTOR",), "arcade", "protector/index.html", "", "protector", "#0e8f6e", "#fdf3d6",
         "Arrows or WASD fly. Z or Space shoots. X smart bomb. C hyperspace. P pauses.", True,
         "KilledByAPixel/LittleJSArcade (protector.html)", "MIT", "Copyright (c) 2026 Frank Force",
         "The LittleJS engine, the menu script and the two helpers are vendored beside the game. The upstream build switcher, which stored a build name and wrote a script tag, is not shipped. The best score is kept under moab-mb-protector and the mute flag under moab-mb-littlejs-global. fetch is closed so the engine's unused network plugins cannot open a connection. Sounds are synthesised. P pauses, because Escape turns the monitor off. The help text no longer names a trademarked game."),
    Game("pinball", "Pinball", ("PINBALL",), "arcade", "pinball/index.html", "", "pinball", "#a83173", "#fdf3d6",
         "Hold Space and release to launch. Left / Right flip. P pauses.",
         True, "KilledByAPixel/LittleJSArcade (Pinball)", "MIT", "Copyright (c) 2026 Frank Force",
         "The self-hosted LittleJS engine and Box2D physics run the original three-ball table. The arcade menus are removed, circles are drawn directly, and synthesized effects run through the CRT sound bridge. Box2D is credited separately in the cartridge files."),
    Game("tetrix", "Tetrix", ("TETRIX",), "puzzle", "tetrix/index.html", "", "tetrix", "#3a2ea8", "#fdf3d6",
         "Left / Right move, Up rotates, Down soft drops, Space hard drops, C holds, P pauses.", True,
         "KilledByAPixel/LittleJSArcade (games/tetrix.html)", "MIT", "Copyright (c) 2026 Frank Force",
         "The LittleJS engine, the shared menu layer and the sound helper are vendored beside the game (MIT). The engine loader's document.write, its build-switch storage key and the engine's Newgrounds gateway are not shipped. Saves use a moab-mb-tetrix: prefix. A finished single-player game reports its score; Escape is the monitor's and P pauses. No remote font, image or request."),
    Game("sudoku", "Sudoku", ("SUDOKU",), "puzzle", "sudoku/index.html", "", "sudoku", "#3b5bdb", "#fdf3d6",
         "Arrows move, digits fill, Backspace clears. N new game, L level.", False,
         "he-is-talha/html-css-javascript-games (06-Sudoku-Game)", "MIT", "Copyright (c) 2024 Talha Bin Yousaf",
         "Its Google font, remote favicon and tenor GIF link are not shipped (system font); the first empty cell is selected so the keys work at once, 1/2/3 pick a level, N starts a new game and L goes back to the levels; a solved board stops taking input. Easy is a 4x4 grid that checks rows and columns only, with no boxes, as upstream; its puzzles are not guaranteed a single solution, and any correct fill wins. Nothing is stored and no score is kept."),
    Game("hangman", "Hangman", ("HANGMAN",), "puzzle", "hangman/index.html", "", "hangman", "#a02f6b", "#fdf3d6",
         "Type letters to guess the word. Enter plays again.", False,
         "he-is-talha/html-css-javascript-games (12-Hangman-Game)", "MIT", "Copyright (c) 2024 Talha Bin Yousaf",
         "Its Google web font and remote favicon are not shipped (the system font is used); the page scales to the monitor, a round restarts with Enter, and the wrong-letter list no longer prints stray commas. The game makes no sound and stores nothing."),
    Game("minefield", "Mine Field", ("MINE", "FIELD"), "puzzle", "minefield/index.html", "", "minefield", "#3f6fcf", "#fdf3d6",
         "Click or Space reveals. Right-click or F flags. Arrows move. N plays again.", False,
         "he-is-talha/html-css-javascript-games (16-Minesweeper-Game)", "MIT", "Copyright (c) 2024 Talha Bin Yousaf",
         "Its remote favicon and promo comments are not shipped (the page is fitted to the monitor on system fonts); the field can be played from the keyboard (arrows, Space, F) or by right-click, a flagged tile is protected from a reveal, the counter shows mines minus flags, the first reveal is never a mine, a round ends with a message in the page and N or Enter starts another without a reload, and the flag and mine are drawn shapes rather than emoji. The game makes no sound and stores nothing."),
    Game("2048", "2048", ("2048",), "puzzle", "2048/index.html", "", "2048", "#c8872b", "#231a00",
         "Arrow keys slide the tiles. N starts over.", True,
         "he-is-talha/html-css-javascript-games (10-2048-Game)", "MIT", "Copyright (c) 2024 Talha Bin Yousaf",
         "Move logic rewritten (the original merged across row ends, spawned on a move that moved nothing, and declared a full board lost while merges remained); win at 2048 and game-over shown in the page; its remote favicon and the remote GIF link in its page are not shipped; the stage scales to the monitor. It has no sound and stores nothing."),
    Game("patternpad", "Pattern Pad", ("PATTERN", "PAD"), "puzzle", "patternpad/index.html", "", "patternpad", "#654199", "#fdf3d6",
         "Watch the pads, then repeat with 1–4 or tap. Enter starts.", True,
         "he-is-talha/html-css-javascript-games (36-Simon-Says-Game)", "MIT", "Copyright (c) 2024 Talha Bin Yousaf",
         "Sequence logic adapted for the CRT with numbered pads, synthesised tones and one point per completed pattern. The layout and cartridge art are original. No remote favicon is shipped."),
    Game("hexpuzzle", "Hex Puzzle", ("HEX", "PUZZLE"), "puzzle", "hexpuzzle/index.html", "", "hexpuzzle", "#277668", "#fdf3d6",
         "Drag shapes into the grid. Fill lines in any direction to clear them.",
         True, "sausi-7/games (hex-puzzle, c97ef8bec4a4ce3154b4345a79aeda3ea2a6a465)", "MIT",
         "Copyright (c) 2026 Saurabh Singh",
         "The hex grid and shapes are drawn in code and fitted to the CRT. The two upstream audio files are omitted. A finished round reports its score."),
    Game("chess", "Chess", ("CHESS",), "board", "chess/index.html", "", "chess", "#8a5230", "#fdf3d6",
         "Click a piece, then a square. Vs a friend, the AI or another player.", False,
         "he-is-talha/html-css-javascript-games (03-Chess-Game)", "MIT", "Copyright (c) 2024 Talha Bin Yousaf",
         "Castling, promotion, check, checkmate and stalemate; no en passant (the upstream's generator highlighted the square but its capture never took the pawn, so this build does not offer the move), and no draw by repetition or the fifty-move rule. Its Outfit webfont and remote favicon are not shipped (system fonts), the mode buttons' emoji are dropped, and the pieces are forced to text presentation so the black pawn never draws as an emoji. Vs Player (#370) is written for this repository (net.js and the server's own rules, apps/shell/chessrules.py): a networked game between two signed-in users of one deployment, kept on the server."),
    Game("seabattle", "Sea Battle", ("SEA", "BATTLE"), "board", "seabattle/index.html", "", "seabattle", "#2c4f9e", "#fdf3d6",
         "Click, or arrows and Enter, to place and fire. R turns a ship.", False,
         "he-is-talha/html-css-javascript-games (48-Battleship-Game)", "MIT", "Copyright (c) 2024 Talha Bin Yousaf",
         "Its Outfit Google font, remote favicon and demo-gif link are not shipped (system fonts); the page is laid out to fit the monitor's 4:3 screen without scrolling; the boards are plain cells instead of buttons, and arrow keys, Enter, R, Backspace and 1-3 play the game (upstream is mouse only); a pending enemy shot is cancelled when a game is restarted (upstream let it fire into the next game); the title is Sea Battle. The game is silent and keeps nothing."),
    Game("checkers", "Checkers", ("CHECKERS",), "board", "checkers/index.html", "", "checkers", "#a3281f", "#fdf3d6",
         "Click a piece, then a square. Pick a level.", False,
         "he-is-talha/html-css-javascript-games (41-Checkers-Game)", "MIT", "Copyright (c) 2024 Talha Bin Yousaf",
         "American draughts against the AI (easy, medium, hard); jumps are optional, as in the upstream, so this is not strict tournament play. Its Outfit webfont, remote favicon and demo-gif link are not shipped (system fonts), the page is laid out to fit the monitor, the king's crown is drawn in CSS, and New Game or Change Level now cancels a pending AI reply or a piece in flight (the upstream let it land on the new board). It makes no sound and stores nothing."),
    Game("ludo", "Ludo", ("LUDO",), "board", "ludo/index.html", "", "ludo", "#0f7a43", "#fdf3d6",
         "Space or Roll throws. Click a token, or press 1 to 4.", True,
         "sausi-7/games (board/ludo)", "MIT", "Copyright (c) 2026 Saurabh Singh",
         "You are red, at the bottom left, against three opponents. A six leaves the yard and is thrown again; landing on another colour off a starred square sends it home; the home column needs an exact throw. The upstream page never ended a game and its route was not a 52-cell loop whose home columns sat on the yards, so the track, the homes and the win are written here. A win scores 1000 plus 100 for each token home, one point per step of a token still out and 2 per capture (twenty count); a loss is that total without the 1000. It makes no sound and stores nothing. An unrelated page in the upstream folder is not shipped."),
    Game("solitaire", "Solitaire", ("SOLITAIRE",), "board", "solitaire/index.html", "", "solitaire", "#a3283f", "#fdf3d6",
         "Click a card, then its place, or drag it. Space draws, U undoes, H hints.", False,
         "he-is-talha/html-css-javascript-games (05-Solitaire-Game)", "MIT", "Copyright (c) 2024 Talha Bin Yousaf",
         "Klondike in three levels (draw 1 with unlimited undo and hints, draw 1 with five undos and hints, draw 3 with neither). Its Source Sans webfont, remote favicon and demo-gif link are not shipped (system fonts); the table is laid out to fit the monitor's screen; keys are added; and the upstream's bugs are fixed: a card taken to a foundation left the card under it face down for good, the cards fanned under the waste's top could be clicked and moved the wrong card, undo left a revealed card face up, Medium's five undos were spent by every move, and a foundation's top card could not be clicked as a place to move to. It keeps no score."),
)

# Third-party code that runs the text adventures, credited beside the games.
COMPONENTS = (
    ("Parchment", "curiousdannii/parchment, release 2026.8.23", "MIT", "The in-browser interactive-fiction interpreter (with its bundled Bocfel Z-machine and jQuery, both MIT), self-hosted. The other virtual machines the full Parchment build carries (Glulx, TADS, Scare) are not shipped."),
    ("Three.js", "mrdoob/three.js, build r99 (three.min.js, 551,410 bytes; shared by the engine-based games, in games/_runtime/three/)", "MIT", "Copyright (c) 2010-2018 three.js authors. Unmodified, self-hosted (the games loaded it from a CDN upstream); Road Hopper is its only user so far. One pinned version is the rule: a game that needs a different one is ported to this one."),
)

ROWS = (("adventure", "Text adventures"), ("arcade", "Arcade"), ("puzzle", "Puzzle"), ("board", "Table and board"))


def by_key(key: str) -> Game | None:
    return next((g for g in GAMES if g.key == key), None)


def flow() -> list[dict]:
    """The games drawer's one continuous flow (#495): every cartridge in registry order (the categories in ROWS order, a category's games in GAMES order), each with the title of the category it OPENS, or None. The first cartridge of a category carries that category's title (a header line above its row, over it); no title takes a slot of its own. Where the rows break is the grid's own business (shell.css, docs/games-drawer-layout.md), so the layout follows the registry and the drawer width and nothing here knows a column count."""
    return [{"game": g, "heading": label if i == 0 else None}
            for kind, label in ROWS
            for i, g in enumerate(g for g in GAMES if g.kind == kind)]


def shelf() -> dict:
    """What the page draws: the shelf's rows and flow, the credits and the trademark note. The same for every viewer: public and signed-in boards are alike."""
    return {
        "flow": flow(),
        "rows": [{"kind": kind, "label": label, "games": [g for g in GAMES if g.kind == kind]} for kind, label in ROWS],
        "credits": GAMES,
        "components": COMPONENTS,
        "trademark": TRADEMARK_NOTE,
    }
