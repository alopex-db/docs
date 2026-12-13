import unittest
import test_import_release_reports as fixtures
import test_publication_release_reports as publication_fixtures
receiver=fixtures.REPORTS
contract=receiver.publication
class PublicProjectionReports(unittest.TestCase):
 def setUp(self):
  self.case=publication_fixtures.PublicationReportsTests();self.case.setUp();self.addCleanup(self.case.doCleanups);self.root=self.case.root
 def source(self):
  record,blobs=self.case.publish();ref=self.case.ref+'-public-'+contract.bundle_digest(blobs);fixtures.git(self.root,'update-ref',ref,self.case.ref);return record,blobs,ref
 def test_projection_keeps_historical_failure_bytes_immutable(self):
  record,blobs,ref=self.source();old=self.root/(contract.stem(record)+'.md');old.parent.mkdir(parents=True,exist_ok=True);old.write_bytes(b'historical immutable failure')
  paths=receiver.import_ref(self.root,ref);self.assertEqual(len(paths),4);self.assertEqual(old.read_bytes(),b'historical immutable failure')
  target=contract.projection_failure_stem(record,contract.bundle_digest(blobs));self.assertEqual((self.root/(target+'.md')).read_bytes(),blobs[contract.stem(record)+'.md'])
  self.assertEqual(receiver.exact_source_ref(self.root,'0.8.16','123','2',failure=True),ref)
 def test_changed_ref_digest_is_rejected(self):
  record,blobs,ref=self.source();wrong=self.case.ref+'-public-'+'0'*64;fixtures.git(self.root,'update-ref',wrong,self.case.ref)
  with self.assertRaisesRegex(ValueError,'digest mismatch'):receiver.import_ref(self.root,wrong)
  self.assertFalse((self.root/'reports/release-verification/v0.8.16/publication-failure-projections').exists())
 def test_ambiguous_projection_is_not_silently_selected(self):
  record,blobs,ref=self.source();fixtures.git(self.root,'update-ref',self.case.ref+'-public-'+'0'*64,self.case.ref)
  with self.assertRaisesRegex(ValueError,'ambiguous'):receiver.exact_source_ref(self.root,'0.8.16','123','2',failure=True)

 def test_scheduled_recovery_skips_both_historical_source_refs(self):
  import sys
  from unittest.mock import patch
  record,blobs,ref=self.source()
  fixtures.git(self.root,'update-ref','refs/remotes/alopex/report/verify-release-v0.8.16-123-1',self.case.ref)
  manifest=self.root/'manifest.txt'
  with patch.object(sys,'argv',['import-release-reports.py','--repo',str(self.root),'--version','0.8.16','--manifest',str(manifest)]):receiver.main()
  self.assertEqual(len(manifest.read_text().splitlines()),4)
