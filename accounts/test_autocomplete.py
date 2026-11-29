from django.test import TestCase
from django.urls import reverse


class CredentialAutocompleteTests(TestCase):
    def test_login_form_declares_credential_autocomplete(self):
        response = self.client.get(reverse('login'))
        self.assertEqual(response.status_code, 200)
        fields = response.context['form'].fields
        self.assertEqual(fields['username'].widget.attrs['autocomplete'], 'username')
        self.assertEqual(fields['password'].widget.attrs['autocomplete'], 'current-password')

    def test_register_form_declares_credential_autocomplete(self):
        response = self.client.get(reverse('register'))
        self.assertEqual(response.status_code, 200)
        fields = response.context['form'].fields
        self.assertEqual(fields['username'].widget.attrs['autocomplete'], 'username')
        self.assertEqual(fields['email'].widget.attrs['autocomplete'], 'email')
        self.assertEqual(fields['password1'].widget.attrs['autocomplete'], 'new-password')
        self.assertEqual(fields['password2'].widget.attrs['autocomplete'], 'new-password')
