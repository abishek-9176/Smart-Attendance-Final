import requests
s = requests.Session()
s.post('http://localhost:5000/', json={"username":"admin", "password":"admin", "role":"staff"})
print(s.get('http://localhost:5000/dashboard').text)
