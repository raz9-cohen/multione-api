import os
import requests

from urllib.parse import urljoin

from bs4 import BeautifulSoup
from fastapi import FastAPI, APIRouter, HTTPException

from normalizers import normalize_toro_machine


app = FastAPI()
router = APIRouter()


TORO_USERNAME = os.getenv("TORO_USERNAME")
TORO_PASSWORD = os.getenv("TORO_PASSWORD")

BASE_URL = "https://shop.thetorocompany.com"
LOGIN_URL = f"{BASE_URL}/identity/pinglogin"
AUTOCOMPLETE_URL = f"{BASE_URL}/api/v1/autocomplete/"
SERIAL_RANGES_URL = f"{BASE_URL}/api/v1/parts/SerialNumber"
ASSEMBLY_DRAWINGS_URL = f"{BASE_URL}/api/v1/parts/assemblydrawings"
ASSEMBLY_DRAWING_DETAILS_URL = (
    f"{BASE_URL}/api/v1/parts/assemblydrawingdetails"
)


# --------------------------------------------------
# LOGIN
# --------------------------------------------------

def create_toro_session():
    if not TORO_USERNAME or not TORO_PASSWORD:
        raise RuntimeError("Toro credentials are not configured.")

    session = requests.Session()
    session.headers["User-Agent"] = "Mozilla/5.0"

    login_page = session.get(LOGIN_URL, timeout=30)
    login_page.raise_for_status()

    soup = BeautifulSoup(login_page.text, "html.parser")
    form = soup.find("form")

    if form is None:
        raise RuntimeError("Toro login form was not found.")

    payload = {}

    for field in form.find_all("input"):
        name = field.get("name")

        if name:
            payload[name] = field.get("value") or ""

    payload["pf.username"] = TORO_USERNAME
    payload["pf.pass"] = TORO_PASSWORD
    payload["pf.ok"] = "clicked"

    login_response = session.post(
        urljoin(login_page.url, form.get("action")),
        data=payload,
        timeout=30,
    )
    login_response.raise_for_status()

    if "shop.thetorocompany.com" not in login_response.url:
        raise RuntimeError("Toro login failed.")

    return session


# --------------------------------------------------
# MODEL SEARCH
# --------------------------------------------------

def find_toro_model(session, model_number):
    response = session.get(
        AUTOCOMPLETE_URL,
        params={
            "WholeGoodSearch": "true",
            "query": model_number,
        },
        timeout=30,
    )
    response.raise_for_status()

    products = response.json().get("products", [])
    wanted = model_number.strip().upper()

    for product in products:
        erp_number = str(
            product.get("erpNumber", "")
        ).strip().upper()

        if erp_number == wanted:
            return product

    return None


# --------------------------------------------------
# SERIAL RANGE
# --------------------------------------------------

def _serial_in_range(serial, start, end):
    serial_text = str(serial).strip()
    start_text = str(start).strip()
    end_text = str(end).strip()

    if (
        serial_text.isdigit()
        and start_text.isdigit()
        and end_text.isdigit()
    ):
        return (
            int(start_text)
            <= int(serial_text)
            <= int(end_text)
        )

    return start_text <= serial_text <= end_text


def find_toro_serial_range(session, model_number, serial):
    response = session.get(
        SERIAL_RANGES_URL,
        params={"modelNumber": model_number},
        timeout=30,
    )
    response.raise_for_status()

    ranges = response.json().get(
        "serialRangeModelList",
        [],
    )

    for serial_range in ranges:
        if _serial_in_range(
            serial,
            serial_range.get("beginningSerialNumber"),
            serial_range.get("endSerialNumber"),
        ):
            return serial_range

    return None


# --------------------------------------------------
# DRAWINGS AND PARTS
# --------------------------------------------------

def get_assembly_drawings(session, mybe):
    response = session.get(
        ASSEMBLY_DRAWINGS_URL,
        params={"mybeNumber": mybe},
        timeout=30,
    )
    response.raise_for_status()

    return response.json().get("assemblyDrawings", [])


def get_assembly_drawing_details(session, mybe, page_id):
    response = session.get(
        ASSEMBLY_DRAWING_DETAILS_URL,
        params={
            "mybeNumber": mybe,
            "pageId": page_id,
        },
        timeout=30,
    )
    response.raise_for_status()

    return response.json()


# --------------------------------------------------
# FULL MACHINE RETRIEVAL
# --------------------------------------------------

def get_toro_machine_data(model_number, serial):
    session = create_toro_session()

    model = find_toro_model(session, model_number)

    if model is None:
        return None

    serial_range = find_toro_serial_range(
        session,
        model_number,
        serial,
    )

    if serial_range is None:
        return None

    mybe = serial_range.get("mybe")

    if mybe is None:
        raise RuntimeError(
            "Toro serial range has no catalog id."
        )

    drawings = []

    for drawing in get_assembly_drawings(session, mybe):
        page_id = drawing.get("pageId")

        if page_id is None:
            continue

        drawings.append(
            get_assembly_drawing_details(
                session,
                mybe,
                page_id,
            )
        )

    return normalize_toro_machine(
        serial=serial,
        model=model,
        serial_range=serial_range,
        drawings=drawings,
    )


# --------------------------------------------------
# API ENDPOINT
# --------------------------------------------------

@router.get("/toro/machine/{model_number}/{serial}")
def toro_machine(model_number: str, serial: str):
    model_number = model_number.strip()
    serial = serial.strip()

    if not model_number or not serial:
        raise HTTPException(
            status_code=400,
            detail="Model number and serial are required.",
        )

    try:
        normalized = get_toro_machine_data(
            model_number,
            serial,
        )

        if normalized is None:
            raise HTTPException(
                status_code=404,
                detail=(
                    f"Toro model {model_number} "
                    f"serial {serial} was not found."
                ),
            )

        return normalized

    except HTTPException:
        raise

    except requests.RequestException as error:
        raise HTTPException(
            status_code=502,
            detail=f"Toro API request failed: {error}",
        )

    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=str(error),
        )


app.include_router(router)
