"""Guest-facing policy text that every channel shares (I5).

Core serves it so that the MCP resource, the agent and the staff console all
read the same words. The version is a hash of the text: callers can cache on it.
"""

from __future__ import annotations

import hashlib

from orderbol_core.search.constraints import ALLERGEN_NOTICE

ALLERGEN_POLICY = f"""# Allergen policy

1. For each dish the menu lists the allergens its recipe is known to contain
   (`allergens_listed`). That list is all the assistant knows about allergens.
2. Never say a dish is safe, allergen-free, or suitable for an allergy, an
   intolerance, a diet or a medical condition. Cross-contact in the kitchen
   cannot be ruled out.
3. When a guest asks about allergens: say what the menu lists for that dish,
   say it is not a guarantee, and offer to bring a staff member.
4. When a guest mentions a severe allergy: hand over to staff before taking
   the order.
5. Give no medical or diet advice.
6. Allergen filters in menu search exclude dishes that list the allergen. They
   do not promise the rest are free of it. With filtered results, say:
   "{ALLERGEN_NOTICE}"
"""


def version_of(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
