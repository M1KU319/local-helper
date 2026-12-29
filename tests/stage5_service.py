"""Synthetic venue, two booking providers. No network, chat or live credentials."""
from __future__ import annotations

from threading import Lock

from pydantic import Field

from local_helper.contracts import Conflict, Contract
from local_helper.agent_tools.host import Permission
from local_helper.tool_schema import Binding, Tool, Verified


class Hall(Contract):
    hall: str = Field(min_length=1, max_length=40)


class Offer(Hall):
    version: str
    capacity: int


class Booking(Hall):
    version: str
    seats: int = Field(ge=1, le=4)


class Ticket(Hall):
    provider: str
    reserved: int


def binding(order: Booking) -> Binding:
    return Binding(order.hall, "book", order.version, to="https://venue.example/book")


class Venue:
    """Independent counters and a provider receipt store survive client/kernel restarts.

    The provider deliberately does not deduplicate. Each invocation after dispatch
    is counted, even if the operation ID has already been observed.
    """
    def __init__(self):
        self.offers = {"loft": "spring", "studio": "fall", "staff": "summer"}
        self.offline = set()
        self.reads = []
        self.requests = []
        self.effects = []
        self.receipts = {}
        self.visible = set()
        self.lookups = []
        self.lock = Lock()
        self.before = self.after = None
        self.mode = "confirmed"

    def quote(self, call: Permission, args: Hall) -> Offer:
        call.require(args.hall)
        if args.hall not in self.offers:
            raise Conflict("no_hall", retryable=False)
        if args.hall == "staff":
            call.protect()
        return Offer(hall=args.hall, version=self.offers[args.hall], capacity=4)

    def read(self, call, args):
        offer = self.quote(call, args)
        self.reads.append(args.model_dump())
        return offer

    def book(self, provider, call: Permission, args: Booking):
        offer = self.quote(call, args)
        if offer.version != args.version:
            raise Conflict("stale_offer", version=offer.version)
        if provider in self.offline:
            raise Conflict("provider_unavailable", dispatched=False)
        if self.before:
            self.before()
        call.dispatch()
        with self.lock:
            self.requests.append((provider, call.operation_id, args.model_dump()))
            n = 1 if self.mode == "partial" else args.seats
            ticket = Ticket(hall=args.hall, provider=provider, reserved=n)
            self.effects.append((call.operation_id, ticket))
            evidence = Verified(ticket, "partial" if n < args.seats else "confirmed")
            self.receipts[call.operation_id, call.device_id] = evidence
        if self.after:
            self.after()
        if self.mode == "lost":
            raise TimeoutError("synthetic provider credential")
        return evidence

    def reconcile(self, key, device):
        with self.lock:
            self.lookups.append((key, device))
            return self.receipts.get((key, device)) if key in self.visible else None

    def tools(self, *providers):
        yield Tool("venue.quote", "Read the local offer and version", Hall, Offer, self.read, resource="venue",
                   errors={"no_hall": "Select an existing hall."}, evidence=("version",))

        def register(provider):
            return Tool(f"venue.{provider}", f"Book seats using provider {provider}", Booking, Ticket,
                        lambda call, args: self.book(provider, call, args),
                        resource="venue", scope="write", effect="external", bind=binding, reconcile=self.reconcile,
                        errors={"no_hall": "Select an existing hall.", "stale_offer": "Read the updated offer.",
                                "provider_unavailable": "No dispatch. Choose an available provider."},
                        evidence=("version", "reserved", "provider"))

        for name in providers:
            yield register(name)
