-- Every document whose text was in the model's context when it answered, kept apart from the documents it cited.
-- The model's summary may repeat text from any document it was given, cited or not, so an answer's text is
-- returned only with a `read` audit row for each of these, and is readable only while its asker can read them all.
-- Answers stored before this column existed have an empty list and keep their cited sources as before.

ALTER TABLE app.answers ADD COLUMN context_document_ids uuid[] NOT NULL DEFAULT '{}';

DROP POLICY own_answer ON app.answers;

-- An answer is readable by its asker, and only while they can read every document it cited and every document
-- its model was given.
CREATE POLICY own_answer ON app.answers FOR ALL TO cw_app
    USING (user_id = app.current_user_id()
           AND source_document_ids <@ ARRAY(SELECT app.readable_documents())
           AND context_document_ids <@ ARRAY(SELECT app.readable_documents()))
    WITH CHECK (user_id = app.current_user_id()
                AND source_document_ids <@ ARRAY(SELECT app.readable_documents())
                AND context_document_ids <@ ARRAY(SELECT app.readable_documents())
                AND run_id IN (SELECT r.id FROM app.runs r));
