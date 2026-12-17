"""OSRS picture questions: (question, right answer, [three wrong answers], image url).

Images come from the OSRS Wiki. They are mixed into /osrsquiz rounds next to the text questions.
"""

WIKI = "https://oldschool.runescape.wiki/images/"

PICTURE_QUESTIONS: list[tuple[str, str, list[str], str]] = [
    # Which boss is this?
    ("Which boss is this?", "General Graardor",
     ["K'ril Tsutsaroth", "Commander Zilyana", "Kree'arra"], WIKI + "General_Graardor.png"),
    ("Which boss is this?", "Kree'arra",
     ["General Graardor", "K'ril Tsutsaroth", "Vorkath"], WIKI + "Kree%27arra.png"),
    ("Which boss is this?", "K'ril Tsutsaroth",
     ["Cerberus", "General Graardor", "Duke Sucellus"], WIKI + "K%27ril_Tsutsaroth.png"),
    ("Which boss is this?", "Commander Zilyana",
     ["Kree'arra", "Verzik Vitur", "Kalphite Queen"], WIKI + "Commander_Zilyana.png"),
    ("Which boss is this?", "Kalphite Queen",
     ["Scorpia", "Giant Mole", "Sarachnis"], WIKI + "Kalphite_Queen.png"),
    ("Which boss is this?", "Giant Mole",
     ["Kalphite Queen", "Scorpia", "Bryophyta"], WIKI + "Giant_Mole.png"),
    ("Which boss is this?", "Scorpia",
     ["Sarachnis", "Kalphite Queen", "Giant Mole"], WIKI + "Scorpia.png"),
    ("Which boss is this?", "Duke Sucellus",
     ["Vardorvis", "The Leviathan", "Cerberus"], WIKI + "Duke_Sucellus.png"),
    ("Which boss is this?", "Vorkath",
     ["King Black Dragon", "Galvek", "Zulrah"], WIKI + "Vorkath.png"),
    ("Which boss is this?", "Corporeal Beast",
     ["Nex", "Cerberus", "Commander Zilyana"], WIKI + "Corporeal_Beast.png"),
    ("Which boss is this?", "TzTok-Jad",
     ["TzKal-Zuk", "Corporeal Beast", "Cerberus"], WIKI + "TzTok-Jad.png"),
    ("Which boss is this?", "Zulrah",
     ["Vorkath", "Kraken", "Hydra"], WIKI + "Zulrah_%28serpentine%29.png"),
    ("Which boss is this?", "Cerberus",
     ["K'ril Tsutsaroth", "Corporeal Beast", "Vorkath"], WIKI + "Cerberus.png"),
    ("Which boss is this?", "King Black Dragon",
     ["Vorkath", "Elvarg", "Galvek"], WIKI + "King_Black_Dragon.png"),
    # Where is this?
    ("Where is this?", "Grand Exchange",
     ["Varrock Square", "Falador Park", "Castle Wars"], WIKI + "Grand_Exchange.png"),
    ("Where is this?", "Lumbridge Castle",
     ["Falador Castle", "Camelot Castle", "Varrock Palace"], WIKI + "Lumbridge_Castle.png"),
    ("Where is this?", "Falador",
     ["Varrock", "Ardougne", "Catherby"], WIKI + "Falador.png"),
    ("Where is this?", "Varrock", ["Falador", "Lumbridge", "Ardougne"], WIKI + "Varrock.png"),
    ("Where is this?", "Barrows", ["Fight Cave", "Mort'ton", "Canifis"], WIKI + "Barrows_minigame.png"),
    ("Where is this?", "Castle Wars",
     ["Soul Wars", "Last Man Standing", "Pest Control"], WIKI + "Castle_Wars.png"),
    ("Where is this?", "Al Kharid", ["Pollnivneach", "Nardah", "Sophanem"], WIKI + "Al_Kharid.png"),
    ("Where is this?", "Ardougne", ["Yanille", "Falador", "Varrock"], WIKI + "Ardougne.png"),
    ("Where is this?", "Catherby", ["Seers' Village", "Rimmington", "Port Sarim"], WIKI + "Catherby.png"),
    ("Where is this?", "Draynor Village", ["Rimmington", "Lumbridge", "Taverley"], WIKI + "Draynor_Village.png"),
    ("Where is this?", "Edgeville", ["Barbarian Village", "Draynor Village", "Taverley"], WIKI + "Edgeville.png"),
    ("Where is this?", "Prifddinas", ["Lletya", "Zanaris", "Darkmeyer"], WIKI + "Prifddinas.png"),
]
