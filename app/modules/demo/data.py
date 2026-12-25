"""Invented restaurants around the centre of Hyderabad. Prices are in rupees."""

CENTRE = (17.385, 78.4867)

Menu = tuple[tuple[str, str, int], ...]

RESTAURANTS: tuple[tuple[str, str, float, float, Menu], ...] = (
    (
        "Charminar Dum House",
        "14 Abids Circle",
        17.3905,
        78.4752,
        (
            ("Chicken Dum Biryani", "Sealed pot, long-grain rice, raita on the side", 320),
            ("Mutton Dum Biryani", "Slow-cooked shoulder, saffron, fried onion", 420),
            ("Paneer Biryani", "Charred paneer, mint, green chilli", 280),
            ("Mirchi ka Salan", "Peanut and sesame gravy, long chillies", 140),
            ("Double ka Meetha", "Bread pudding, cardamom milk, cashew", 120),
        ),
    ),
    (
        "Idli & Company",
        "3 Station Road, Nampally",
        17.3872,
        78.4691,
        (
            ("Ghee Podi Idli", "Four idlis tossed in gunpowder and ghee", 110),
            ("Masala Dosa", "Crisp, with potato palya and two chutneys", 130),
            ("Pesarattu Upma", "Green gram dosa folded over upma", 140),
            ("Medu Vada", "Two, with sambar", 90),
            ("Filter Coffee", "Decoction and hot milk, in a flask", 60),
        ),
    ),
    (
        "Tandoor Junction",
        "88 Himayat Nagar Main Road",
        17.4012,
        78.4848,
        (
            ("Chicken Tikka Roll", "Rumali roti, pickled onion, mint chutney", 190),
            ("Butter Chicken", "Tomato and fenugreek gravy", 340),
            ("Dal Makhani", "Black lentils simmered overnight", 240),
            ("Garlic Naan", "From the clay oven, brushed with butter", 60),
            ("Tandoori Mushrooms", "Yoghurt, ajwain, lemon", 230),
        ),
    ),
    (
        "Green Bowl Kitchen",
        "21 Narayanguda Lane",
        17.3958,
        78.4934,
        (
            ("Millet Pulao Bowl", "Foxtail millet, beans, roasted peanut", 210),
            ("Sprout Chaat", "Moong, pomegranate, tamarind", 150),
            ("Palak Paneer Bowl", "Spinach, paneer, brown rice", 260),
            ("Buttermilk", "Curry leaf and ginger", 50),
        ),
    ),
    (
        "Wok on Fire",
        "7 Koti Market Street",
        17.3828,
        78.4801,
        (
            ("Chilli Garlic Noodles", "High flame, spring onion", 200),
            ("Chicken Manchurian", "Dry, with green chilli and soy", 260),
            ("Veg Fried Rice", "Carrot, beans, white pepper", 180),
            ("Hot and Sour Soup", "Mushroom, bamboo, vinegar", 130),
        ),
    ),
    (
        "Kulfi Corner",
        "2 Kachiguda Crossroads",
        17.3869,
        78.4989,
        (
            ("Malai Kulfi", "Reduced milk, cut from the block", 90),
            ("Falooda", "Rose, basil seed, vermicelli, kulfi", 160),
            ("Mango Lassi", "Banganapalle mango", 110),
            ("Gulab Jamun", "Three, warm", 100),
        ),
    ),
)
