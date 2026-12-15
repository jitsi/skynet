import os
import shutil
from pathlib import Path

import pytest

from skynet.modules.ttt.rag.zip_extractor.main import extract_files


class TestExtractFiles:
    @pytest.mark.asyncio
    async def test_extract_files(self):
        """
        Test extract_files function retrieves all files in all folders.
        """

        # create two folders, each containing 2 subfolders with 2 files each
        folders = [Path('temp/folder_1'), Path('temp/folder_2')]

        for folder in folders:
            os.makedirs(folder, exist_ok=True)

        for folder in folders:
            for i in range(2):
                subfolder = f'{folder}/subfolder_{i}'
                os.makedirs(subfolder, exist_ok=True)

                for j in range(2):
                    file = f'{subfolder}/file_{j}.txt'
                    with open(file, 'w') as f:
                        f.write(f'Hello, world! {i} {j}')

        # create two zip files, each containing the two folders
        zip_files = ['temp/test1', 'temp/test2']

        for folder, zip_file in zip(folders, zip_files):
            shutil.make_archive(zip_file, 'zip', folder)

        extracted_files = await extract_files([f'{file}.zip' for file in zip_files], 'temp')
        expected_files = [
            'temp/archives/test1/subfolder_0/file_0.txt',
            'temp/archives/test1/subfolder_0/file_1.txt',
            'temp/archives/test1/subfolder_1/file_0.txt',
            'temp/archives/test1/subfolder_1/file_1.txt',
            'temp/archives/test2/subfolder_0/file_0.txt',
            'temp/archives/test2/subfolder_0/file_1.txt',
            'temp/archives/test2/subfolder_1/file_0.txt',
            'temp/archives/test2/subfolder_1/file_1.txt',
        ]

        try:
            assert set(extracted_files) == set(expected_files)
        finally:
            # remove extracted files
            shutil.rmtree('temp')

    @pytest.mark.asyncio
    async def test_extract_files_same_folder_name(self, tmp_path):
        """
        Test that archives which map to the same folder name don't list each other's files twice.
        """

        first = tmp_path / 'docs.zip'
        second = tmp_path / 'docs.zip.zip'

        for archive, name in [(first, 'a.txt'), (second, 'b.txt')]:
            source = tmp_path / f'src_{name}'
            source.mkdir()
            (source / name).write_text('Hello, world!')
            shutil.make_archive(str(archive).removesuffix('.zip'), 'zip', source)

        extracted_files = await extract_files([str(first), str(second)], str(tmp_path / 'out'))

        assert sorted(Path(f).name for f in extracted_files) == ['a.txt', 'b.txt']
        assert len(set(extracted_files)) == len(extracted_files)
