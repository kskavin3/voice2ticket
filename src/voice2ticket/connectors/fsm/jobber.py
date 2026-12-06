"""Version-pinned Jobber GraphQL job and note operations."""

from voice2ticket.connectors.base import WorkOrder
from .common import FsmConnector, ProviderError, WriteRejected, pages


class Jobber(FsmConnector):
    name = "Jobber"
    number_field = "jobNumber"
    closed_statuses = {"archived", "closed"}
    fields = "id jobNumber title instructions jobStatus property { name address { street1 city } }"
    note_mutation = """mutation($id: EncodedId!, $text: String!, $validateOnly: Boolean!) {
      jobCreateNote(jobId: $id, input: {message: $text}) @skip(if: $validateOnly) {
        userErrors { message }
      }
    }"""

    def graphql(self, document, **variables):
        result = self.client.request("POST", "", body={"query": document, "variables": variables})
        if result.get("errors"):
            if document.lstrip().startswith("mutation") and "data" not in result:
                # GraphQL request errors precede execution. A partial execution includes data.
                raise WriteRejected("Jobber rejected the mutation before execution. Check the API version and app scopes.")
            raise ProviderError("Jobber rejected the GraphQL operation. Check the API version and app scopes.")
        return result["data"]

    def connection(self, document, extract, **variables):
        after = None
        for _ in pages():
            data = extract(self.graphql(document, after=after, **variables))
            yield from data["nodes"]
            if not data["pageInfo"]["hasNextPage"]:
                return
            cursor = data["pageInfo"]["endCursor"]
            if not cursor or cursor == after:
                raise ProviderError("Jobber returned an invalid pagination cursor.")
            after = cursor

    def records(self, number=None):
        query = """query($after: String, $term: String) {
          jobs(first: 50, after: $after, searchTerm: $term) {
            nodes { FIELDS } pageInfo { hasNextPage endCursor }
          }
        }""".replace("FIELDS", self.fields)
        yield from self.connection(query, lambda data: data["jobs"], term=number)

    def order(self, row):
        prop = row.get("property") or {}
        address = prop.get("address") or {}
        site = " ".join(filter(None, [prop.get("name"), address.get("street1"), address.get("city")]))
        return WorkOrder(row["id"], f'{row["jobNumber"]} · {row.get("title") or ""}', row["jobStatus"],
                         site=site, description=row.get("instructions") or "")

    def get(self, key):
        data = self.graphql("query($id: EncodedId!) { job(id: $id) { FIELDS } }".replace("FIELDS", self.fields), id=key)
        if not data.get("job"):
            raise ProviderError("Jobber job unavailable.")
        return self.order(data["job"])

    def notes(self, key):
        query = """query($id: EncodedId!, $after: String) { job(id: $id) {
          notes(first: 50, after: $after) {
            nodes { ... on JobNote { id message createdAt } }
            pageInfo { hasNextPage endCursor }
          }
        } }"""
        for row in self.connection(query, lambda data: data["job"]["notes"], id=key):
            if "message" in row:
                yield {"id": row["id"], "created": row["createdAt"], "body": row["message"] or ""}

    def mutation(self, document, operation, **variables):
        payload = self.graphql(document, **variables)[operation]
        if payload["userErrors"]:
            raise WriteRejected(f"Jobber rejected {operation}. Check the record fields and permissions.")
        return payload

    def add_note(self, key, text):
        self.mutation(self.note_mutation, "jobCreateNote", id=key, text=text, validateOnly=False)

    def check_note_schema(self, key):
        # GraphQL validates the operation, but skips its sole mutation field.
        self.graphql(self.note_mutation, id=key, text="Schema check", validateOnly=True)

    def create(self, fields, title, details):
        payload = self.mutation("""mutation($input: JobCreateAttributes!) {
          jobCreate(input: $input) { job { id } userErrors { message } }
        }""", "jobCreate", input={**fields, "title": title, "instructions": details})
        return payload["job"]["id"]
