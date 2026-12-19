"""Create explicitly synthetic master data for local demonstrations; no GPS/status events are added."""
from datetime import date, timedelta
import json

from sqlalchemy import select

from app.database import SessionLocal
from app.models import (
    Customer, CustomerRouteAssignment, DistributionFacility, OperationalSetting,
    PermanentRoute, Product, RoutePolygonVersion, Subscription,
    SubscriptionRevision, SubscriptionRevisionItem,
)


DEMO_CENTER = (78.4000, 17.4000)  # Illustrative only; not an operational facility location.


def seed_demo_data():
    with SessionLocal() as db:
        plant = db.scalar(select(DistributionFacility).where(DistributionFacility.facility_code == "DEMO-PLANT"))
        if plant is None:
            plant = DistributionFacility(facility_code="DEMO-PLANT", name="[DEMO ONLY] Plant", facility_type="plant")
            db.add(plant)
            db.flush()
        centre = db.scalar(select(DistributionFacility).where(DistributionFacility.facility_code == "DEMO-DC"))
        if centre is None:
            centre = DistributionFacility(facility_code="DEMO-DC", name="[DEMO ONLY] Distribution Centre",
                facility_type="distribution_centre", parent_facility_id=plant.id)
            db.add(centre)
            db.flush()
        store = db.scalar(select(DistributionFacility).where(DistributionFacility.facility_code == "DEMO-STORE"))
        if store is None:
            store = DistributionFacility(facility_code="DEMO-STORE", name="[DEMO ONLY] Dark Store",
                facility_type="dark_store", parent_facility_id=centre.id)
            db.add(store)
            db.flush()
        setting_key = f"facility_coordinates:{store.id}"
        if db.scalar(select(OperationalSetting).where(OperationalSetting.key == setting_key)) is None:
            db.add(OperationalSetting(key=setting_key, value_json=json.dumps({
                "latitude": DEMO_CENTER[1], "longitude": DEMO_CENTER[0], "demo_data": True,
            }), description="Synthetic demo depot coordinates; not operational data"))
        route = db.scalar(select(PermanentRoute).where(PermanentRoute.route_code == "DEMO-ROUTE-01"))
        if route is None:
            route = PermanentRoute(route_code="DEMO-ROUTE-01", dark_store_id=store.id)
            db.add(route)
            db.flush()
        polygon = db.scalar(select(RoutePolygonVersion).where(RoutePolygonVersion.route_id == route.id,
                                                              RoutePolygonVersion.version_no == 1))
        if polygon is None:
            lon, lat = DEMO_CENTER
            geometry = {"type": "Polygon", "coordinates": [[[lon - .05, lat - .05], [lon + .05, lat - .05],
                [lon + .05, lat + .05], [lon - .05, lat + .05], [lon - .05, lat - .05]]]}
            polygon = RoutePolygonVersion(route_id=route.id, version_no=1,
                polygon_geojson=json.dumps(geometry), is_active=True,
                change_reason="Synthetic local demo polygon")
            db.add(polygon)
            db.flush()

        product = db.scalar(select(Product).where(Product.sku == "DEMO-MILK-750"))
        if product is None:
            product = Product(sku="DEMO-MILK-750", name="[DEMO ONLY] Milk 750 ml", quantity_unit="litre")
            db.add(product)
            db.flush()
        demo_customers = [
            ("DEMO-CUSTOMER-01", "[DEMO ONLY] Customer A", DEMO_CENTER[1] + .005, DEMO_CENTER[0] + .004),
            ("DEMO-CUSTOMER-02", "[DEMO ONLY] Customer B", DEMO_CENTER[1] - .006, DEMO_CENTER[0] + .009),
            ("DEMO-CUSTOMER-03", "[DEMO ONLY] Customer C", DEMO_CENTER[1] + .008, DEMO_CENTER[0] - .007),
        ]
        for code, name, latitude, longitude in demo_customers:
            customer = db.scalar(select(Customer).where(Customer.phone == code))
            if customer is None:
                customer = Customer(name=name, phone=code, address=f"[DEMO ONLY] Address for {code}",
                    latitude=latitude, longitude=longitude, delivery_instructions="Synthetic demo record",
                    is_demo_data=True)
                db.add(customer)
                db.flush()
            if db.scalar(select(CustomerRouteAssignment).where(CustomerRouteAssignment.customer_id == customer.id,
                    CustomerRouteAssignment.valid_to.is_(None))) is None:
                db.add(CustomerRouteAssignment(customer_id=customer.id, route_id=route.id,
                    polygon_version_id=polygon.id, assignment_source="polygon",
                    valid_from=date.today(), assigned_by_user_id=None))
            subscription = db.scalar(select(Subscription).where(Subscription.customer_id == customer.id))
            if subscription is None:
                subscription = Subscription(customer_id=customer.id, status="active")
                db.add(subscription)
                db.flush()
                revision = SubscriptionRevision(subscription_id=subscription.id, version_no=1, status="active",
                    effective_from=date.today(), changed_by_user_id=None)
                db.add(revision)
                db.flush()
                db.add(SubscriptionRevisionItem(revision_id=revision.id, product_id=product.id, line_no=1,
                    quantity=1, quantity_unit="litre", packet_count=1))
        db.commit()
        print("Inserted or verified explicitly labelled DEMO ONLY facilities, route, polygon, customers, product and subscriptions.")
        print("No rider locations, GPS points, delivery events, delivery statuses, or live tracking data were created.")


if __name__ == "__main__":
    seed_demo_data()
