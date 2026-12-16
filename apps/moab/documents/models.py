from django.db import models


class Document(models.Model):
    """A file a person uploaded (#321): their own data source. Per user (`owner_sub`, the Agora `sub`) and nobody else's: every read and delete is keyed by it.

    `content` is the stored COPY of the upload (the person's original is never touched); the rows it was staged into are its `tables`. Deleting the document deletes both, permanently (the tables
    cascade), so there is no half-deleted state. A document has no visibility state of its own (#395): it is its owner's source. On a public-only scope only the demo identity's documents are eligible (#517)."""

    owner_sub = models.CharField(max_length=64, db_index=True)
    name = models.CharField(max_length=200, help_text="the file's name as uploaded (display only, never a path)")
    extension = models.CharField(max_length=8)
    size_bytes = models.PositiveBigIntegerField()
    content = models.BinaryField(help_text="the stored copy of the upload")
    notes = models.JSONField(default=list, blank=True, help_text="what staging left out or changed (a cut table, an unreadable part), said to the person on upload and to the model in the schema notes")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = '"moab_local"."documents_document"'
        ordering = ["id"]

    def __str__(self):
        return self.name


class DocumentTable(models.Model):
    """One staged table of a document: a sheet, a SQLite table, a JSON record list, or the `passage` table of a text document. The rows are what a question reads; they are the staged data."""

    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="tables")
    position = models.PositiveSmallIntegerField()
    name = models.CharField(max_length=40, help_text="the entity's name in the schema (lowercase letters and underscores)")
    label = models.CharField(max_length=200, blank=True, help_text="the sheet, table or section as the file names it")
    columns = models.JSONField(default=list, help_text="[{name, type, label}] in file order; the type is a schema type")
    rows = models.JSONField(default=list, help_text="[{column name: value}]: integers, decimal STRINGS, ISO dates, booleans and text, as the schema's types say")
    row_count = models.PositiveIntegerField(default=0)
    truncated = models.BooleanField(default=False, help_text="the file had more rows than are staged")

    class Meta:
        db_table = '"moab_local"."documents_documenttable"'
        ordering = ["document_id", "position"]
        constraints = [models.UniqueConstraint(fields=["document", "name"], name="one_table_name_per_document")]
