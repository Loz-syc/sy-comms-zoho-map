import hmac
import json
import math
import re
from pathlib import Path

import numpy as np
import pandas as pd
import requests
import streamlit as st
import streamlit.components.v1 as components


# ============================================================
# CONFIGURATION
# ============================================================

MODULES = ("Accounts", "Leads", "Deals")

ZOHO_SCOPES = ",".join([
    "ZohoCRM.modules.accounts.READ",
    "ZohoCRM.modules.leads.READ",
    "ZohoCRM.modules.deals.READ",
    "ZohoCRM.coql.READ",
    "ZohoCRM.users.READ",
])

CRM_BASE_URL = "https://crm.zoho.eu/crm/org20098805637/tab"

BASE_DIR = Path(__file__).parent
LOGO_PATH = BASE_DIR / "sy-comms-logo.png"
POSTCODE_FILE = BASE_DIR / "uk-postcodes.csv.gz"

DEFAULT_ACCOUNTS_URL = "https://accounts.zoho.eu"

FULL_POSTCODE = re.compile(
    r"(?:GIR0AA|[A-Z]{1,2}[0-9][A-Z0-9]?[0-9][A-Z]{2})"
)

POSTCODE_PREFIX = re.compile(
    r"[A-Z]{1,2}(?:[0-9][A-Z0-9]?)?"
)

FIELD_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

st.set_page_config(
    page_title="SY Comms CRM Map",
    page_icon=str(LOGO_PATH) if LOGO_PATH.is_file() else None,
    layout="wide",
)


# ============================================================
# PASSWORD PROTECTION
# ============================================================

def require_password():
    try:
        password = st.secrets["access"]["password"]
    except (FileNotFoundError, KeyError):
        password = ""

    if not isinstance(password, str) or not password.strip():
        st.error("Configure the map password in Streamlit Secrets.")
        st.stop()

    if not st.session_state.get("authenticated", False):

        if LOGO_PATH.is_file():
            st.image(str(LOGO_PATH), width=150)

        st.title("SY Comms CRM Map")

        with st.form("login", clear_on_submit=True):
            entered = st.text_input("Password", type="password")
            submitted = st.form_submit_button("Sign in", type="primary")

        if submitted:
            if hmac.compare_digest(entered.encode(), password.encode()):
                st.session_state["authenticated"] = True
                st.rerun()

            st.error("Incorrect password.")

        st.stop()

    if st.sidebar.button("Sign out"):
        st.session_state.clear()
        st.rerun()


require_password()


# ============================================================
# BRANDING
# ============================================================

if LOGO_PATH.is_file():
    logo_col, title_col = st.columns(
        [1, 7], vertical_alignment="center"
    )

    with logo_col:
        st.image(str(LOGO_PATH), width=140)

    with title_col:
        st.title("CRM Map")
else:
    st.title("SY Comms CRM Map")


# ============================================================
# GENERAL HELPERS
# ============================================================

def normalise_postcode(value):
    return "".join(str(value or "").upper().split())


def clean_label(value, fallback="Not set"):
    return str(value or "").strip() or fallback


def safe_json(value):
    return (
        json.dumps(value, allow_nan=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def crm_record_url(module, record_id):
    deal_tab = st.secrets["zoho"].get(
        "deal_crm_tab", "Potentials"
    )

    tabs = {
        "Accounts": "Accounts",
        "Leads": "Leads",
        "Deals": deal_tab,
    }

    record_id = str(record_id)

    if not record_id.isdigit():
        return ""

    tab = tabs[module]

    if not FIELD_NAME.fullmatch(tab):
        return ""

    return f"{CRM_BASE_URL}/{tab}/{record_id}"


def telephone_numbers(*values):
    numbers = []
    seen = set()

    for value in values:
        display = str(value or "").strip()

        dial = re.sub(r"[\s().-]", "", display)

        if not re.fullmatch(r"\+?[0-9]{3,18}", dial):
            continue

        if dial not in seen:
            numbers.append({
                "display": display,
                "dial": dial,
            })
            seen.add(dial)

    return numbers


def validate_account_name(name):
    if not name:
        return

    if len(name) < 2 or not all(
        character.isalnum() or character in " &.,()-/"
        for character in name
    ):
        raise RuntimeError(
            "Search using at least two characters from the account name. "
            "For names with apostrophes, use part of the name."
        )


# ============================================================
# POSTCODE DIRECTORY
# ============================================================

@st.cache_resource(show_spinner=False)
def load_postcode_directory():

    if not POSTCODE_FILE.is_file():
        raise RuntimeError(
            "uk-postcodes.csv.gz is missing. Upload it beside app.py."
        )

    directory = pd.read_csv(
        POSTCODE_FILE,
        compression="gzip",
        usecols=[
            "full_postcode",
            "outcode",
            "postcode_area",
            "latitude",
            "longitude",
        ],
        dtype={
            "full_postcode": str,
            "outcode": str,
            "postcode_area": str,
        },
    )

    directory["postcode"] = (
        directory["full_postcode"]
        .fillna("")
        .str.upper()
        .str.replace(r"\s+", "", regex=True)
    )

    for column in ("outcode", "postcode_area"):
        directory[column] = (
            directory[column]
            .fillna("")
            .str.upper()
            .str.strip()
        )

    directory["latitude"] = pd.to_numeric(
        directory["latitude"], errors="coerce"
    )

    directory["longitude"] = pd.to_numeric(
        directory["longitude"], errors="coerce"
    )

    directory = directory.dropna(
        subset=["latitude", "longitude"]
    )

    directory = directory[
        ~directory["postcode_area"].isin(
            ["BT", "JE", "GY", "IM"]
        )
    ]

    directory = directory[
        directory["latitude"].between(49.8, 61.0)
        & directory["longitude"].between(-8.8, 2.1)
        & directory["postcode"].str.fullmatch(FULL_POSTCODE)
    ]

    return (
        directory.drop_duplicates(subset=["postcode"])
        .set_index("postcode")
    )


def distance_miles(latitude, longitude, target_lat, target_lon):

    earth_radius = 3958.7613

    lat1 = math.radians(latitude)
    lon1 = math.radians(longitude)

    lat2 = np.radians(target_lat)
    lon2 = np.radians(target_lon)

    delta_lat = lat2 - lat1
    delta_lon = lon2 - lon1

    a = (
        np.sin(delta_lat / 2) ** 2
        + np.cos(lat1)
        * np.cos(lat2)
        * np.sin(delta_lon / 2) ** 2
    )

    return earth_radius * 2 * np.arcsin(
        np.sqrt(np.clip(a, 0, 1))
    )


def find_search_centre(directory, postcode):

    if FULL_POSTCODE.fullmatch(postcode):

        if postcode not in directory.index:
            raise RuntimeError(
                "Postcode not found in the Great Britain directory."
            )

        matching = directory.loc[[postcode]]

    elif POSTCODE_PREFIX.fullmatch(postcode):

        if postcode.isalpha():
            matching = directory[
                directory["postcode_area"] == postcode
            ]
        else:
            matching = directory[
                directory["outcode"] == postcode
            ]

    else:
        raise RuntimeError(
            "Enter a postcode or prefix such as TF, SY1 or ST20 0BF."
        )

    if matching.empty:
        raise RuntimeError("No location found for that postcode.")

    return {
        "postcode": postcode,
        "latitude": float(matching["latitude"].mean()),
        "longitude": float(matching["longitude"].mean()),
    }


@st.cache_data(ttl=86400, max_entries=64, show_spinner=False)
def find_nearby_districts(postcode, radius):

    directory = load_postcode_directory()
    centre = find_search_centre(directory, postcode)

    distances = distance_miles(
        centre["latitude"],
        centre["longitude"],
        directory["latitude"].to_numpy(),
        directory["longitude"].to_numpy(),
    )

    nearby = directory[distances <= radius]

    districts = sorted({
        district
        for district in nearby["outcode"]
        if re.fullmatch(
            r"(?:GIR|[A-Z]{1,2}[0-9][A-Z0-9]?)",
            district,
        )
    })

    return centre, districts


# ============================================================
# ZOHO AUTHENTICATION
# ============================================================

def request_zoho_token(config, grant_type, credential):

    accounts_url = config.get(
        "accounts_url", DEFAULT_ACCOUNTS_URL
    ).strip().rstrip("/")

    credential_field = (
        "code"
        if grant_type == "authorization_code"
        else "refresh_token"
    )

    response = requests.post(
        f"{accounts_url}/oauth/v2/token",
        data={
            "grant_type": grant_type,
            "client_id": config["client_id"].strip(),
            "client_secret": config["client_secret"].strip(),
            credential_field: credential.strip(),
        },
        timeout=30,
        allow_redirects=False,
    )

    result = response.json()

    if isinstance(result, dict) and response.ok:
        if result.get("access_token"):
            return result

    error = result.get("error") if isinstance(result, dict) else ""

    messages = {
        "invalid_code": "Zoho rejected the code or refresh token.",
        "invalid_client": "Check your Zoho Client ID and data centre.",
        "invalid_client_secret": "Check your Zoho Client Secret.",
    }

    raise RuntimeError(
        messages.get(error, "Could not authenticate with Zoho.")
    )


def show_token_setup(config):

    setup_password = config.get("setup_password")

    if not isinstance(setup_password, str) or not setup_password:
        return

    with st.expander("Zoho token setup"):

        st.code(ZOHO_SCOPES, language="text")

        with st.form("token_setup", clear_on_submit=True):

            password = st.text_input(
                "Setup password", type="password"
            )

            code = st.text_input(
                "Zoho authorisation code", type="password"
            )

            submitted = st.form_submit_button(
                "Generate refresh token"
            )

        if not submitted:
            return

        if not hmac.compare_digest(
            password.encode(), setup_password.encode()
        ):
            st.error("Incorrect setup password.")
            return

        try:
            result = request_zoho_token(
                config, "authorization_code", code
            )
        except (
            RuntimeError,
            requests.RequestException,
            ValueError,
            KeyError,
        ):
            st.error("Token exchange failed. Generate a fresh code.")
            return

        refresh_token = result.get("refresh_token")

        if refresh_token:

            st.success("Copy this line into Streamlit Secrets.")

            st.code(
                f"refresh_token = {json.dumps(refresh_token)}",
                language="toml",
            )

        else:
            st.error("Zoho did not return a refresh token.")


# ============================================================
# ZOHO USERS AND OWNERS
# ============================================================

def load_zoho_users(session, api_domain):

    users = {}
    page = 1

    while True:

        response = session.get(
            f"{api_domain.rstrip('/')}/crm/v8/users",
            params={
                "type": "AllUsers",
                "page": page,
                "per_page": 200,
            },
            timeout=30,
            allow_redirects=False,
        )

        if response.status_code == 204:
            break

        if response.status_code != 200:
            raise RuntimeError(
                "Could not retrieve Zoho users."
            )

        payload = response.json()

        for user in payload.get("users", []):

            name = user.get("full_name") or " ".join(
                filter(None, [
                    user.get("first_name"),
                    user.get("last_name"),
                ])
            )

            users[str(user["id"])] = name or str(user["id"])

        if not payload.get("info", {}).get("more_records"):
            break

        page += 1

    return users


def get_record_owner(record, users):

    owner = record.get("Owner") or {}

    if not isinstance(owner, dict):
        owner = {}

    owner_id = str(owner.get("id") or "")

    owner_name = (
        users.get(owner_id)
        or owner.get("name")
        or (f"Owner {owner_id}" if owner_id else "Not set")
    )

    return owner_id, owner_name


# ============================================================
# ZOHO SEARCH
# ============================================================

def combine_conditions(conditions, operator):

    if not conditions:
        return ""

    combined = f"({conditions[0]})"

    for condition in conditions[1:]:
        combined = f"({combined} {operator} ({condition}))"

    return combined


def query_zoho(session, api_domain, module, fields, criteria):

    if not criteria:
        return []

    endpoint = f"{api_domain.rstrip('/')}/crm/v8/coql"

    columns = ", ".join(dict.fromkeys(("id", *fields)))

    records = {}

    for offset in range(0, 100_000, 2000):

        query = (
            f"select {columns} from {module} "
            f"where {criteria} "
            f"order by id asc limit {offset}, 2000"
        )

        response = session.post(
            endpoint,
            json={"select_query": query},
            timeout=60,
            allow_redirects=False,
        )

        if response.status_code == 204:
            return list(records.values())

        if response.status_code != 200:

            try:
                code = response.json().get("code", "")
            except (ValueError, AttributeError):
                code = ""

            if not isinstance(code, str) or not re.fullmatch(
                r"[A-Z_]{1,60}", code
            ):
                code = ""

            if response.status_code in (401, 403):
                raise RuntimeError(
                    f"Zoho denied the {module} search. "
                    "Check module permissions and COQL scope."
                )

            raise RuntimeError(
                f"Zoho search failed for {module} "
                f"(HTTP {response.status_code} {code})."
            )

        result = response.json()

        for record in result.get("data", []):
            records[str(record["id"])] = record

        if not result["info"]["more_records"]:
            return list(records.values())

    raise RuntimeError(
        f"Too many {module} match. Reduce the search radius."
    )


def search_module(
    session,
    api_domain,
    module,
    fields,
    postcode_field,
    name_field,
    districts,
    account_name,
):

    records = {}

    if districts is not None:
        batches = [
            districts[index:index + 20]
            for index in range(0, len(districts), 20)
        ]
    else:
        batches = [None]

    for batch in batches:

        conditions = []

        if batch:

            postcode_conditions = [
                f"{postcode_field} like '{district}%'"
                for district in batch
            ]

            conditions.append(
                combine_conditions(postcode_conditions, "or")
            )

        if account_name:

            if not name_field:
                continue

            conditions.append(
                f"{name_field} like '%{account_name}%'"
            )

        criteria = combine_conditions(conditions, "and")

        matches = query_zoho(
            session,
            api_domain,
            module,
            fields,
            criteria,
        )

        for record in matches:
            records[str(record["id"])] = record

    return list(records.values())


@st.cache_data(ttl=600, max_entries=32, show_spinner=False)
def load_crm_records(modules, districts, account_name):

    config = st.secrets["zoho"]

    validate_account_name(account_name)

    token = request_zoho_token(
        config,
        "refresh_token",
        config["refresh_token"],
    )

    api_domain = token.get("api_domain")

    if not api_domain:
        raise RuntimeError("Zoho did not return the CRM API domain.")

    account_postcode = config.get(
        "account_postcode_field", "Post_Code"
    )

    account_type = config.get(
        "account_type_field", "Account_Type"
    )

    lead_postcode = config.get(
        "lead_postcode_field", "Zip_Code"
    )

    deal_type = config.get(
        "deal_type_field", "Deal_Type"
    )

    account_phone = config.get(
        "account_phone_field", "Phone"
    )

    lead_phone = config.get(
        "lead_phone_field", "Phone"
    )

    lead_mobile = config.get(
        "lead_mobile_field", "Mobile"
    )

    for field in (
        account_postcode,
        account_type,
        lead_postcode,
        deal_type,
        account_phone,
        lead_phone,
        lead_mobile,
    ):
        if not isinstance(field, str) or not FIELD_NAME.fullmatch(field):
            raise RuntimeError("Check your Zoho field API names.")

    fields = {
        "Accounts": (
            "Account_Name",
            account_postcode,
            account_type,
            account_phone,
            "Owner",
        ),
        "Leads": (
            "Full_Name",
            "Company",
            lead_postcode,
            lead_phone,
            lead_mobile,
            "Owner",
        ),
        "Deals": (
            "Deal_Name",
            "Stage",
            "Account_Name",
            deal_type,
            "Owner",
        ),
    }

    postcode_fields = {
        "Accounts": account_postcode,
        "Leads": lead_postcode,
        "Deals": f"Account_Name.{account_postcode}",
    }

    name_fields = {
        "Accounts": "Account_Name",
        "Leads": None,
        "Deals": "Account_Name.Account_Name",
    }

    requested = set(modules)

    if "Deals" in requested:
        requested.add("Accounts")

    if account_name:
        requested.discard("Leads")

    raw = {}
    errors = []
    failed_modules = set()
    users = {}

    with requests.Session() as session:

        session.headers["Authorization"] = (
            f"Zoho-oauthtoken {token['access_token']}"
        )

        try:
            users = load_zoho_users(session, api_domain)

        except (
            RuntimeError,
            requests.RequestException,
            ValueError,
            KeyError,
        ):
            errors.append(
                "Could not retrieve Zoho owner names. "
                "Owner IDs may be displayed."
            )

        for module in MODULES:

            if module not in requested:
                continue

            try:

                raw[module] = search_module(
                    session,
                    api_domain,
                    module,
                    fields[module],
                    postcode_fields[module],
                    name_fields[module],
                    districts,
                    account_name,
                )

            except RuntimeError as error:
                errors.append(str(error))
                failed_modules.add(module)

            except (
                requests.RequestException,
                ValueError,
                KeyError,
                TypeError,
            ):
                errors.append(
                    f"Could not retrieve {module} from Zoho."
                )
                failed_modules.add(module)

    records = []
    account_lookup = {}

    # ACCOUNTS

    for account in raw.get("Accounts", []):

        account_id = str(account["id"])

        postcode = normalise_postcode(
            account.get(account_postcode)
        )

        category = clean_label(account.get(account_type))

        owner_id, owner_name = get_record_owner(
            account, users
        )

        phones = telephone_numbers(
            account.get(account_phone)
        )

        account_lookup[account_id] = {
            "postcode": postcode,
            "phones": phones,
            "name": clean_label(
                account.get("Account_Name"), ""
            ),
        }

        if "Accounts" in modules:

            records.append({
                "id": f"Accounts:{account_id}",
                "module": "Accounts",
                "name": clean_label(
                    account.get("Account_Name"),
                    "Unnamed account",
                ),
                "postcode": postcode,
                "account_type": category,
                "owner_id": owner_id,
                "owner": owner_name,
                "phones": phones,
                "url": crm_record_url("Accounts", account_id),
                "detail": (
                    f"Account type: {category}"
                    f" · Owner: {owner_name}"
                ),
            })

    # LEADS

    for lead in raw.get("Leads", []):

        lead_id = str(lead["id"])

        company = clean_label(
            lead.get("Company"), ""
        )

        name = clean_label(
            lead.get("Full_Name"),
            company or "Unnamed lead",
        )

        owner_id, owner_name = get_record_owner(
            lead, users
        )

        phones = telephone_numbers(
            lead.get(lead_phone),
            lead.get(lead_mobile),
        )

        details = [
            company if company != name else "",
            f"Owner: {owner_name}",
        ]

        records.append({
            "id": f"Leads:{lead_id}",
            "module": "Leads",
            "name": name,
            "company": company,
            "postcode": normalise_postcode(
                lead.get(lead_postcode)
            ),
            "owner_id": owner_id,
            "owner": owner_name,
            "phones": phones,
            "url": crm_record_url("Leads", lead_id),
            "detail": " · ".join(filter(None, details)),
        })

    # DEALS

    for deal in raw.get("Deals", []):

        deal_id = str(deal["id"])
        account = deal.get("Account_Name") or {}

        if not isinstance(account, dict):
            account = {}

        linked_id = str(account.get("id") or "")
        linked = account_lookup.get(linked_id, {})

        stage = clean_label(deal.get("Stage"))
        category = clean_label(deal.get(deal_type))

        owner_id, owner_name = get_record_owner(
            deal, users
        )

        account_name_label = (
            linked.get("name")
            or clean_label(account.get("name"), "")
        )

        details = [
            account_name_label,
            f"Stage: {stage}",
            f"Deal type: {category}",
            f"Owner: {owner_name}",
        ]

        records.append({
            "id": f"Deals:{deal_id}",
            "module": "Deals",
            "name": clean_label(
                deal.get("Deal_Name"), "Unnamed deal"
            ),
            "company": account_name_label,
            "postcode": linked.get("postcode", ""),
            "stage": stage,
            "deal_type": category,
            "owner_id": owner_id,
            "owner": owner_name,
            "phones": linked.get("phones", []),
            "url": crm_record_url("Deals", deal_id),
            "detail": " · ".join(filter(None, details)),
        })

    if "Accounts" in failed_modules and "Deals" in modules:
        failed_modules.add("Deals")

    return records, errors, failed_modules


# ============================================================
# GEOGRAPHICAL FILTERING
# ============================================================

def locate_records(records, centre, radius):

    directory = load_postcode_directory()

    located = []
    missing = 0
    outside = 0

    for record in records:

        postcode = record["postcode"]

        if not postcode or postcode not in directory.index:
            missing += 1
            continue

        location = directory.loc[postcode]

        latitude = float(location["latitude"])
        longitude = float(location["longitude"])

        distance = None

        if centre is not None:

            distance = float(distance_miles(
                centre["latitude"],
                centre["longitude"],
                latitude,
                longitude,
            ))

            if distance > radius:
                outside += 1
                continue

        located.append({
            **record,
            "location": [latitude, longitude],
            "distance": (
                round(distance, 1)
                if distance is not None
                else None
            ),
        })

    return sorted(
        located,
        key=lambda record: (
            record["distance"]
            if record["distance"] is not None
            else 0,
            record["name"].casefold(),
        ),
    ), missing, outside


# ============================================================
# OWNER FILTERS
# ============================================================

def select_owner_filters(records, modules):

    owner_filters = {}

    owner_labels = {
        "Accounts": "Account Owner",
        "Deals": "Deal Owner",
        "Leads": "Lead Owner",
    }

    if not modules:
        return owner_filters

    st.subheader("Filter by owner")

    columns = st.columns(len(modules))

    for column, module in zip(columns, modules):

        with column:

            owner_options = {
                record["owner_id"]: record["owner"]
                for record in records
                if record["module"] == module
            }

            select_all = st.checkbox(
                f"Select all {owner_labels[module].lower()}s",
                value=True,
                key=f"all_owners_{module}",
            )

            chosen = st.multiselect(
                owner_labels[module],
                sorted(
                    owner_options,
                    key=lambda owner_id:
                        owner_options[owner_id].casefold(),
                ),
                format_func=lambda owner_id:
                    owner_options.get(owner_id, owner_id),
                disabled=select_all,
                key=f"owner_filter_{module}",
                placeholder="Choose owners",
            )

            owner_filters[module] = (
                None if select_all else set(chosen)
            )

    return owner_filters


# ============================================================
# CLICKABLE DASHBOARD
# ============================================================

def open_module_results(module):

    layers = st.session_state.get("map_layers", [])

    if module not in layers:
        st.session_state["map_layers"] = [
            item for item in MODULES
            if item in layers or item == module
        ]

    st.session_state["view_records"] = module


def show_dashboard(records, modules, failed_modules, account_name):

    columns = st.columns(3)

    for column, module in zip(columns, MODULES):

        matching = [
            record for record in records
            if record["module"] == module
        ]

        with column:

            with st.container(border=True):

                st.markdown(f"**{module}**")

                unavailable = (
                    bool(account_name) and module == "Leads"
                )

                if unavailable:
                    title = "Clear account name"
                elif module not in modules:
                    title = "Enable layer"
                elif module in failed_modules:
                    title = "Search failed"
                else:
                    title = f"{len(matching):,} — View records"

                st.button(
                    title,
                    key=f"dashboard_{module}",
                    use_container_width=True,
                    on_click=open_module_results,
                    args=(module,),
                    disabled=unavailable,
                )

    view_module = st.session_state.get("view_records")

    if view_module not in modules:
        return

    st.subheader(f"{view_module} — Search results")

    if st.button("Close results"):
        st.session_state.pop("view_records", None)
        st.rerun()

    rows = []

    for record in records:

        if record["module"] != view_module:
            continue

        row = {
            "Name": record["name"],
            "Postcode": record["postcode"],
            "Owner": record["owner"],
            "Telephone": " / ".join(
                phone["display"]
                for phone in record["phones"]
            ),
            "Distance (miles)": record["distance"],
        }

        if view_module == "Accounts":
            row["Account Type"] = record["account_type"]

        if view_module == "Leads":
            row["Company"] = record.get("company", "")

        if view_module == "Deals":
            row["Account"] = record.get("company", "")
            row["Deal Type"] = record["deal_type"]
            row["Deal Stage"] = record["stage"]

        row["Zoho CRM"] = record["url"]

        rows.append(row)

    if rows:
        st.dataframe(
            pd.DataFrame(rows),
            hide_index=True,
            use_container_width=True,
            column_config={
                "Zoho CRM": st.column_config.LinkColumn(
                    "Zoho CRM",
                    display_text="Open record",
                ),
                "Distance (miles)": st.column_config.NumberColumn(
                    "Distance (miles)",
                    format="%.1f",
                ),
            },
        )
    elif view_module in failed_modules:
        st.warning("This module's search failed. Refresh Zoho records.")
    else:
        st.info("No records match the current filters.")


# ============================================================
# MAP HTML
# ============================================================

MAP_HTML = """
<!doctype html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport"
          content="width=device-width, initial-scale=1">

    <link rel="stylesheet"
          href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">

    <style>

        body {
            margin: 0;
            font-family: Arial, sans-serif;
            color: #35217a;
        }

        #map {
            height: 650px;
            border-radius: 14px;
            border: 1px solid #ded7ee;
        }

        .leaflet-popup-content {
            min-width: 240px;
        }

        .leaflet-popup-content strong {
            color: #35217a;
        }

        .popup-record {
            padding: 12px 0;
            border-bottom: 1px solid #e5e0ef;
        }

        .popup-record:last-child {
            border-bottom: 0;
        }

        .record-title {
            font-weight: bold;
            color: #35217a;
            font-size: 14px;
            margin-bottom: 6px;
        }

        .record-detail {
            color: #555;
            font-size: 12px;
            line-height: 1.5;
        }

        .popup-actions {
            display: flex;
            flex-wrap: wrap;
            gap: 6px;
            margin-top: 10px;
        }

        .crm-link,
        .dial-link {
            display: inline-block;
            padding: 7px 9px;
            border-radius: 5px;
            text-decoration: none;
            font-weight: bold;
            font-size: 11px;
        }

        .leaflet-container a.crm-link {
            background: #35217a;
            color: white;
        }

        .leaflet-container a.dial-link {
            background: #e7f3ed;
            color: #166534;
        }

        .no-phone {
            font-size: 11px;
            color: #777;
        }

        .layer-dot {
            display: inline-block;
            width: 9px;
            height: 9px;
            border-radius: 50%;
            margin-right: 5px;
        }

    </style>
</head>

<body>

<div id="map"></div>

<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>

<script>

const data = __MAP_DATA__;

if (typeof L === 'undefined') {
    document.getElementById('map').textContent =
        'Map could not load. Please refresh.';
} else {
    drawMap();
}

function buildPopup(module, records) {

    const popup = document.createElement('div');

    const heading = document.createElement('strong');
    heading.textContent = module;
    popup.append(heading);

    for (const record of records) {

        const container = document.createElement('div');
        container.className = 'popup-record';

        const title = document.createElement('div');
        title.className = 'record-title';
        title.textContent = record.name;
        container.append(title);

        const details = document.createElement('div');
        details.className = 'record-detail';

        const parts = [
            record.postcode,
            record.detail
        ];

        if (record.distance !== null) {
            parts.push(record.distance + ' miles');
        }

        details.textContent = parts.filter(Boolean).join(' · ');
        container.append(details);

        const actions = document.createElement('div');
        actions.className = 'popup-actions';

        for (const phone of record.phones) {

            if (!/^[+]?[0-9]{3,18}$/.test(phone.dial)) {
                continue;
            }

            const call = document.createElement('a');
            call.className = 'dial-link';
            call.href = 'tel:' + phone.dial;
            call.textContent = '☎ ' + phone.display;

            if (module === 'Deals') {
                call.title = 'Call the linked Account';
            } else {
                call.title = 'Click to dial';
            }

            actions.append(call);
        }

        if (record.url) {

            const link = document.createElement('a');
            link.className = 'crm-link';
            link.href = record.url;
            link.target = '_blank';
            link.rel = 'noopener noreferrer';
            link.textContent = 'Open in Zoho ↗';

            actions.append(link);
        }

        container.append(actions);

        if (!record.phones.length) {

            const missing = document.createElement('p');
            missing.className = 'no-phone';
            missing.textContent = 'No telephone number available';
            container.append(missing);
        }

        popup.append(container);
    }

    return popup;
}

function drawMap() {

    const gbBounds = L.latLngBounds(
        [49.8, -8.8],
        [61.0, 2.1]
    );

    const map = L.map('map', {
        minZoom: 4,
        maxZoom: 19,
        maxBounds: gbBounds,
        maxBoundsViscosity: 0.8
    }).fitBounds(gbBounds);

    L.tileLayer(
        'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
        {
            maxZoom: 19,
            noWrap: true,
            attribution:
                '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
        }
    ).addTo(map);

    const colours = {
        Accounts: '#35217A',
        Leads: '#15803D',
        Deals: '#4292C6'
    };

    const layers = {};
    const overlays = {};
    const bounds = L.latLngBounds([]);

    for (const module of data.modules) {

        layers[module] = L.layerGroup().addTo(map);

        const dot =
            '<span class="layer-dot" style="background:' +
            colours[module] + '"></span>';

        overlays[dot + module] = layers[module];
    }

    const locations = new Map();

    for (const record of data.records) {

        const key = JSON.stringify(record.location);

        if (!locations.has(key)) {
            locations.set(key, new Map());
        }

        const groups = locations.get(key);

        if (!groups.has(record.module)) {
            groups.set(record.module, []);
        }

        groups.get(record.module).push(record);
    }

    const radii = {
        Accounts: 8,
        Leads: 13,
        Deals: 18
    };

    for (const groups of locations.values()) {

        const shared = groups.size > 1;

        for (const [module, records] of groups) {

            const location = records[0].location;

            L.circleMarker(location, {
                radius: shared ? radii[module] : 8,
                color: colours[module],
                fillColor: colours[module],
                fill: !shared,
                fillOpacity: 0.75,
                weight: 3
            })
            .bindPopup(buildPopup(module, records), {
                maxHeight: 350,
                maxWidth: 360
            })
            .addTo(layers[module]);

            bounds.extend(location);
        }
    }

    if (data.centre) {

        const centre = [
            data.centre.latitude,
            data.centre.longitude
        ];

        const circle = L.circle(centre, {
            radius: data.radius * 1609.344,
            color: '#35217A',
            fillColor: '#4292C6',
            fillOpacity: 0.07,
            weight: 2,
            interactive: false
        }).addTo(map);

        circle.bringToBack();

        const popup = document.createElement('span');

        popup.textContent =
            data.centre.postcode +
            ' · ' +
            data.radius +
            '-mile search radius';

        L.marker(centre)
            .addTo(map)
            .bindPopup(popup);

        overlays['Search radius'] = circle;

        map.fitBounds(
            circle.getBounds(),
            { padding: [25, 25], maxZoom: 14 }
        );

    } else if (bounds.isValid()) {

        map.fitBounds(
            bounds,
            { padding: [35, 35], maxZoom: 14 }
        );
    }

    if (Object.keys(overlays).length) {

        L.control.layers(
            {},
            overlays,
            { collapsed: false }
        ).addTo(map);
    }

    L.control.scale({
        imperial: true,
        metric: false
    }).addTo(map);
}

</script>

</body>
</html>
"""


# ============================================================
# SEARCH INTERFACE
# ============================================================

try:
    config = st.secrets["zoho"]
except (FileNotFoundError, KeyError):
    st.error("Add your Zoho credentials to Streamlit Secrets.")
    st.stop()

show_token_setup(config)

modules = st.multiselect(
    "Map layers",
    MODULES,
    default=list(MODULES),
    key="map_layers",
)

# Initialise a local hit-list search after the existing password check.
if not st.session_state.get("initial_postcode_loaded"):
    initial_postcode = normalise_postcode(st.query_params.get("postcode", ""))
    if FULL_POSTCODE.fullmatch(initial_postcode) or POSTCODE_PREFIX.fullmatch(initial_postcode):
        st.session_state["postcode_input"] = initial_postcode
        st.session_state["search_values"] = (initial_postcode, "")
    st.session_state["initial_postcode_loaded"] = True

with st.form("crm_search"):

    col1, col2 = st.columns(2)

    with col1:

        entered_postcode = st.text_input(
            "Postcode or prefix",
            placeholder="TF, SY1 or ST20 0BF",
            max_chars=12,
            key="postcode_input",
        )

    with col2:

        entered_name = st.text_input(
            "Account name",
            placeholder="Search company name",
            max_chars=100,
            key="account_name_input",
        )

    submitted = st.form_submit_button(
        "Search CRM",
        type="primary",
    )

if submitted:

    st.session_state["search_values"] = (
        normalise_postcode(entered_postcode),
        entered_name.strip(),
    )

col1, col2 = st.columns([3, 1])

with col1:

    radius = st.select_slider(
        "Search radius (miles)",
        options=list(range(10, 101, 10)),
        value=10,
    )

with col2:

    if st.button("Refresh Zoho records"):
        load_crm_records.clear()

    def clear_results():
        st.session_state.pop("search_values", None)
        st.session_state.pop("view_records", None)
        st.session_state["postcode_input"] = ""
        st.session_state["account_name_input"] = ""

    st.button("Clear results", on_click=clear_results)

postcode, account_name = st.session_state.get(
    "search_values", ("", "")
)

active_modules = tuple(
    module
    for module in modules
    if not (account_name and module == "Leads")
)

centre = None
selected = []
failed_modules = set()

if account_name and "Leads" in modules:

    st.info(
        "Account name searches cover Accounts and linked Deals. "
        "Clear the account name to include Leads."
    )


# ============================================================
# PERFORM SEARCH
# ============================================================

if postcode or account_name:

    try:

        validate_account_name(account_name)

        districts = None

        if postcode:

            with st.spinner("Finding nearby postcode districts…"):

                centre, districts = find_nearby_districts(
                    postcode, radius
                )

            st.caption(
                f"Searching within {radius} miles of {postcode} · "
                f"{len(districts):,} postcode districts"
            )

        records = []
        errors = []

        if active_modules:

            with st.spinner("Searching Zoho CRM…"):

                records, errors, failed_modules = load_crm_records(
                    active_modules,
                    tuple(districts)
                    if districts is not None
                    else None,
                    account_name,
                )

        for error in errors:
            st.warning(error)

        located, missing, outside = locate_records(
            records, centre, radius
        )

        account_types = []
        deal_types = []
        deal_stages = []

        # ACCOUNT TYPE FILTER

        if "Accounts" in active_modules:

            account_options = {
                record["account_type"]
                for record in located
                if record["module"] == "Accounts"
            }

            account_options.update(
                config.get("account_type_options", [])
            )

            account_types = st.multiselect(
                "Account types",
                sorted(account_options, key=str.casefold),
                placeholder="All account types",
            )

        # DEAL FILTERS

        if "Deals" in active_modules:

            type_col, stage_col = st.columns(2)

            with type_col:

                deal_types = st.multiselect(
                    "Deal types",
                    sorted({
                        record["deal_type"]
                        for record in located
                        if record["module"] == "Deals"
                    }),
                    placeholder="All deal types",
                )

            with stage_col:

                deal_stages = st.multiselect(
                    "Deal stages",
                    sorted({
                        record["stage"]
                        for record in located
                        if record["module"] == "Deals"
                    }),
                    placeholder="All deal stages",
                )

        # OWNER FILTERS

        owner_filters = select_owner_filters(
            located, active_modules
        )

        # APPLY ALL FILTERS

        for record in located:

            allowed_owners = owner_filters.get(
                record["module"]
            )

            if allowed_owners is not None:
                if record["owner_id"] not in allowed_owners:
                    continue

            if record["module"] == "Accounts":

                if account_types:
                    if record["account_type"] not in account_types:
                        continue

            if record["module"] == "Deals":

                if deal_types:
                    if record["deal_type"] not in deal_types:
                        continue

                if deal_stages:
                    if record["stage"] not in deal_stages:
                        continue

            selected.append(record)

        # INDIVIDUAL RECORD SELECTION

        mode = st.radio(
            "Show on map",
            [
                "All matching records",
                "Select individual records",
            ],
            horizontal=True,
        )

        if mode == "Select individual records":

            by_id = {
                record["id"]: record
                for record in selected
            }

            chosen = st.multiselect(
                "Choose records",
                list(by_id),
                format_func=lambda record_id: (
                    f"{by_id[record_id]['name']} "
                    f"({by_id[record_id]['module']})"
                ) if record_id in by_id else record_id,
            )

            selected = [
                by_id[record_id]
                for record_id in chosen
                if record_id in by_id
            ]

        # CLICKABLE DASHBOARD

        show_dashboard(
            selected,
            active_modules,
            failed_modules,
            account_name,
        )

        st.caption(
            f"{len(selected):,} records mapped · "
            f"{missing:,} missing or unrecognised postcode · "
            f"{outside:,} outside the selected radius"
        )

    except RuntimeError as error:

        st.error(str(error))

    except (
        requests.RequestException,
        ValueError,
        KeyError,
        TypeError,
        OSError,
    ):

        st.error(
            "The search failed. Check your postcode directory "
            "and Zoho settings, then try again."
        )

else:

    st.info(
        "Enter a postcode, prefix or account name to begin."
    )


# ============================================================
# DISPLAY MAP
# ============================================================

map_data = {
    "records": [
        {
            "name": record["name"],
            "module": record["module"],
            "postcode": record["postcode"],
            "detail": record["detail"],
            "location": record["location"],
            "distance": record["distance"],
            "phones": record["phones"],
            "url": record["url"],
        }
        for record in selected
    ],
    "modules": active_modules,
    "centre": centre,
    "radius": radius,
}

html = MAP_HTML.replace(
    "__MAP_DATA__",
    safe_json(map_data),
    1,
)

components.html(
    html,
    height=665,
)

st.caption(
    "Postcode data: Postcodes UK (postcodesuk.com), UK Postcodes, "
    "September 2026. Contains public sector information licensed "
    "under the Open Government Licence v3.0; additional source "
    "rights and attribution statements apply."
)
