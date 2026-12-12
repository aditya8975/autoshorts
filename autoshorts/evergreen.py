"""Safe, well-documented Wikipedia articles used when live trend ideas fail validation.

They are only candidates: each one still has to pass the same checks (exists, long enough, not a biography,
not blocked, not covered recently, and an LLM must find a surprising question the article itself answers).
Add your own in config.yaml under channel.evergreen_titles.
"""

EVERGREEN_TITLES = [
    # animals
    "Octopus", "Tardigrade", "Mantis shrimp", "Axolotl", "Pistol shrimp", "Platypus", "Cuttlefish",
    "Bombardier beetle", "Electric eel", "Naked mole-rat", "Hummingbird", "Arctic tern", "Albatross",
    "Chameleon", "Pangolin", "Narwhal", "Humpback whale", "Sperm whale", "Giant squid", "Anglerfish",
    "Vampire squid", "Leafcutter ant", "Honey bee", "Monarch butterfly", "Emperor penguin", "Wood frog",
    "Sloth", "Owl", "Peacock spider", "Archerfish", "Flying squirrel", "Seahorse", "Crow", "Elephant",
    # nature and Earth
    "Bioluminescence", "Aurora", "Lightning", "Rainbow", "Giant sequoia", "Baobab", "Mimosa pudica",
    "Venus flytrap", "Coral reef", "Mariana Trench", "Geyser", "Obsidian", "Amber", "Diamond", "Graphene",
    "Aerogel", "Tornado", "Glacier", "Volcano", "Cave", "Bamboo", "Mycorrhiza", "Salt flat",
    # space
    "Black hole", "Neutron star", "Pulsar", "Supernova", "Voyager 1", "Voyager Golden Record",
    "Great Red Spot", "Olympus Mons", "Europa (moon)", "Enceladus", "Titan (moon)", "Io (moon)",
    "Kuiper belt", "Oort cloud", "Parker Solar Probe", "James Webb Space Telescope",
    "Hubble Space Telescope", "International Space Station", "Apollo 13", "Solar eclipse",
    "Comet", "Asteroid belt", "Milky Way", "Saturn", "Venus",
    # inventions, structures, technology
    "Antikythera mechanism", "Rosetta Stone", "Printing press", "Compass", "Lighthouse", "Panama Canal",
    "Eiffel Tower", "Hoover Dam", "Great Wall of China", "Stonehenge", "Great Pyramid of Giza",
    "Transistor", "Hard disk drive", "QR code", "Global Positioning System", "Quartz clock",
    "Optical fiber", "Lithium-ion battery", "Maglev", "Concorde", "Periscope", "Lens", "Telescope",
    "Barcode", "Zipper", "Velcro", "Microwave oven", "Wright Flyer", "Bessemer process",
]
