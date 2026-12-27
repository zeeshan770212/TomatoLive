"""Public logins for reviewers, listed in the README. Works only where ENABLE_TEST_LOGINS=true,
which production refuses:

python -m app.modules.auth.test_logins

Running it again puts back whatever visitors changed. There is no staff login here, because staff
can see the details of real customers.
"""

import sys

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.infrastructure.database import transaction
from app.models import MenuItem, Restaurant, Rider, User
from app.modules.auth.security import hash_password, verify_password

CUSTOMER, RESTAURANT, RIDER = "customer@tomato.test", "restaurant@tomato.test", "rider@tomato.test"
CUSTOMER_CODE = "246810"
PASSWORD = "tomato-test-2026"
MENU = (
    ("Paneer Butter Masala", "Main course", "VEG", 24000),
    ("Chicken Dum Biryani", "Biryani", "NON_VEG", 32000),
    ("Butter Naan", "Breads", "VEG", 5000),
    ("Double ka Meetha", "Desserts", "VEG", 12000),
)


def is_customer(email: str) -> bool:
    return get_settings().enable_test_logins and email == CUSTOMER


def _user(session: Session, email: str, role: str, name: str, phone: str) -> User:
    user = session.scalar(select(User).where(func.lower(User.email) == email, User.role == role))
    if user is None:
        user = User(email=email, role=role)
        session.add(user)
    user.full_name, user.phone, user.is_active = name, phone, True
    if role != "CUSTOMER" and not verify_password(PASSWORD, user.password_hash):
        user.password_hash = hash_password(PASSWORD)
    session.flush()
    return user


def restore() -> None:
    with transaction() as session:
        _user(session, CUSTOMER, "CUSTOMER", "Test Customer", "9000000001")
        owner = _user(session, RESTAURANT, "RESTAURANT", "Test Owner", "9000000002")
        courier = _user(session, RIDER, "RIDER", "Test Rider", "9000000003")

        restaurant = session.scalar(select(Restaurant).where(Restaurant.user_id == owner.id))
        if restaurant is None:
            restaurant = Restaurant(user_id=owner.id)
            session.add(restaurant)
        restaurant.name = "Charminar Test Kitchen"
        restaurant.address_text = "Himayat Nagar Main Road, Hyderabad 500029"
        restaurant.latitude, restaurant.longitude = 17.4005, 78.4867
        restaurant.cuisines = ["Hyderabadi", "North Indian"]
        restaurant.approval_status, restaurant.is_active = "APPROVED", True
        restaurant.opens_at = restaurant.closes_at = None
        restaurant.is_accepting_orders = True
        session.flush()
        dishes = select(MenuItem.name).where(MenuItem.restaurant_id == restaurant.id)
        present = set(session.scalars(dishes))
        for name, category, food_type, price in MENU:
            if name not in present:
                session.add(
                    MenuItem(
                        restaurant_id=restaurant.id,
                        name=name,
                        category=category,
                        food_type=food_type,
                        price_minor=price,
                    )
                )

        rider = session.scalar(select(Rider).where(Rider.user_id == courier.id))
        if rider is None:
            rider = Rider(user_id=courier.id, capacity=2)
            session.add(rider)
        rider.approval_status, rider.is_enabled = "APPROVED", True
        rider.vehicle_type = "MOTORCYCLE"


def main() -> None:
    if not get_settings().enable_test_logins:
        sys.exit("Test logins are off: set ENABLE_TEST_LOGINS=true")
    restore()
    print("The test logins are ready")


if __name__ == "__main__":
    main()
