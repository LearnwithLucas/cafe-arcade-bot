"""Santa's Christmas Brain Battle (Day 10 of The Safespot's 12 Days of Christmas, 18 December 2026).

Four rounds with a break between each. Questions keep the order written here (easy first); the answer
options are shuffled. Shape: (question, right answer, [three wrong answers], image url or None).
OSRS facts were checked on the OSRS Wiki; clan facts come from the clan leaders and Wise Old Man (18 Dec 2026).
"""

WIKI = "https://oldschool.runescape.wiki/images/"

TITLE = "\U0001F385 Santa's Christmas Brain Battle"
SUBTITLE = "Day 10 of The Safespot's 12 Days of Christmas"
PRIZES = ["3M", "2M", "1M"]  # 1st, 2nd, 3rd

ROUNDS = [
    ("What is this?", "Easy start: name the item, the boss, the cape or the person.", [
        ("Which item is this?", "Santa hat", ["Red partyhat", "Bunny ears", "Christmas cracker"],
         WIKI + "Santa_hat_detail.png"),
        ("Which item is this?", "Abyssal whip", ["Abyssal tentacle", "Dragon scimitar", "Rune scimitar"],
         WIKI + "Abyssal_whip_detail.png"),
        ("Which skill cape is this?", "Agility", ["Thieving", "Hunter", "Ranged"], WIKI + "Agility_cape_detail.png"),
        ("Which boss is this?", "King Black Dragon", ["Vorkath", "Elvarg", "Galvek"], WIKI + "King_Black_Dragon.png"),
        ("Who is this?", "Hans", ["Duke Horacio", "Father Aereck", "Bob"], WIKI + "Hans.png"),
        ("Which item is this?", "Rubber chicken", ["Raw chicken", "Cooked chicken", "Easter egg"],
         WIKI + "Rubber_chicken_detail.png"),
    ]),
    ("Where in Gielinor?", "Where is this, and where do you find it?", [
        ("Where is this?", "Grand Exchange", ["Varrock Square", "Falador Park", "Castle Wars"], WIKI + "Grand_Exchange.png"),
        ("Where is this?", "Canifis", ["Port Phasmatys", "Mort'ton", "Burgh de Rott"], WIKI + "Canifis.png"),
        ("Where is this?", "Rellekka", ["Neitiznot", "Jatizso", "Miscellania"], WIKI + "Rellekka.png"),
        ("Where do you fight this boss?", "Zul-Andra", ["Kraken Cove", "Ungael", "Lunar Isle"],
         WIKI + "Zulrah_%28serpentine%29.png"),
        ("Where does the Wise Old Man live?", "Draynor Village", ["Varrock", "Lumbridge", "Falador"],
         WIKI + "Wise_Old_Man.png"),
        ("Where do you fight this boss?", "Under Falador Park", ["Under Lumbridge Castle", "Draynor Sewers",
                                                                 "Edgeville Dungeon"], WIKI + "Giant_Mole.png"),
    ]),
    ("Bosses, waves and drops", "Hitpoints, waves and who drops what.", [
        ("How many waves does the Fight Cave have?", "63", ["50", "60", "69"], WIKI + "TzTok-Jad.png"),
        ("How many hitpoints does TzTok-Jad have?", "250", ["200", "300", "350"], WIKI + "TzTok-Jad.png"),
        ("Which boss drops this pet?", "Vorkath", ["King Black Dragon", "Zulrah", "Galvek"],
         WIKI + "Vorki_%28follower%29.png"),
        ("What drops the Dragon warhammer?", "Lizardman shaman", ["General Graardor", "Vorkath", "Kalphite Queen"],
         WIKI + "Dragon_warhammer_detail.png"),
        ("Where does the Twisted bow come from?", "Chambers of Xeric", ["Theatre of Blood", "Tombs of Amascut", "Nex"],
         WIKI + "Twisted_bow_detail.png"),
        ("How many hitpoints does the Corporeal Beast have?", "2,000", ["1,500", "2,500", "3,000"],
         WIKI + "Corporeal_Beast.png"),
    ]),
    ("Trick questions and The Safespot", "How well do you know the clan?", [
        ("What was the last Skill of the Week?", "Thieving", ["Hunter", "Agility", "Fishing"],
         WIKI + "Thieving_cape_detail.png"),
        ("What colour is The Safespot's banner?", "Red", ["Blue", "Green", "Gold"], None),
        ("When was the last Safespot drop party?", "Yesterday", ["Last week", "Last month", "There has never been one"],
         None),
        ("EnterQxQ is the leader, but who is the real boss?", "dyvaq99", ["killi0naire8", "Sir Var Rock", "beantown dad"],
         None),
        ("?eman eht si tahw ,sdrawkcab 09Bzew daer uoy fI", "wezB90", ["wezB09", "weZb90", "09Bzew"], None),
        ("How much total XP does The Safespot have?", "7.82b", ["5.94b", "9.31b", "11.2b"], None),
        ("How many members does The Safespot have?", "193", ["148", "216", "250"], None),
        ("Which Safespot member has the most total XP?", "Teaks", ["KazuSuzu", "3xRebuild", "Ranix"], None),
    ]),
]
